"""為每個目標建立獨立的 detached Git worktree。"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import uuid
from pathlib import Path
from typing import Any, TypedDict

from java_environment import JavaEnvironmentError, resolve_java
from maven_layout import (
    ROOT,
    build_root,
    find_module,
    is_specification,
    missing_pom_message,
    read_source,
    source_codec,
    source_modules,
    candidate_file,
    SOURCE_ROOT,
)
from probe_build import probe_once
from read_unit_test_specs import check_specs
from submit_unit_test import command_error, git, location_problem, publish_target
from unit_test_brief import build_brief, write_brief
from unit_test_plan import (
    PlanError,
    classify,
    pending,
    preview,
    read_inventory,
    read_plan,
    skipped_reasons,
    write_plan,
    write_report,
)
from unit_test_records import Assignment, Brief, SkipEntry, TestEntry
from unit_test_worktree import (
    GIT_TIMEOUT_SECONDS,
    WorktreeError,
    read_run,
    run_file,
    utf8_copies,
    write_run,
)
from validate_unit_test import (
    RequestError,
    cancelled,
    install_signal_handlers,
    run_command,
)

WORKTREE_DIRECTORY = "unit-test-worktrees"
MAXIMUM_PROBLEMS = 10


def repo_root(value: str) -> Path:
    repo = Path(value).resolve()
    if not repo.is_dir():
        raise RequestError("專案根目錄不存在")
    if not any((repo / module / "pom.xml").is_file() for module in source_modules(repo)):
        raise RequestError(missing_pom_message(repo, ROOT))
    return repo


def worktree_path(repo: Path, target_class: str) -> tuple[Path, str]:
    simple_name = target_class.rsplit(".", 1)[-1]
    slug = re.sub(r"[^a-z0-9]+", "-", simple_name.lower()).strip("-") or "test"
    relative = f"{WORKTREE_DIRECTORY}/{slug}-{uuid.uuid4()}"
    return repo / relative, relative


def remove_worktree(repo: Path, worktree: Path) -> None:
    run_command(
        ["git", "-C", str(repo), "worktree", "remove", "--force", str(worktree)],
        cwd=repo,
        timeout=GIT_TIMEOUT_SECONDS,
        env=None,
        allow_cancelled=True,
    )
    if worktree.exists():
        shutil.rmtree(worktree, ignore_errors=True)


def worktrees_ignored(repo: Path) -> bool:
    result = run_command(
        ["git", "-C", str(repo), "check-ignore", "-q", f"{WORKTREE_DIRECTORY}/example"],
        cwd=repo,
        timeout=GIT_TIMEOUT_SECONDS,
        env=None,
    )
    if result.returncode not in (0, 1):
        raise command_error(result, "無法檢查 Git 排除設定")
    return result.returncode == 0


def ignore_worktrees(repo: Path) -> None:
    """專案沒有排除工作樹目錄時，寫入只存在本機的 info/exclude，不改專案的 .gitignore。"""
    if worktrees_ignored(repo):
        return
    exclude = repo / git(repo, "rev-parse", "--git-path", "info/exclude")
    exclude.parent.mkdir(parents=True, exist_ok=True)
    content = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
    separator = "\n" if content and not content.endswith("\n") else ""
    with exclude.open("a", encoding="utf-8") as stream:
        stream.write(f"{separator}/{WORKTREE_DIRECTORY}/\n")
    if not worktrees_ignored(repo):
        raise RequestError(f"專案的 Git 設定不允許排除 {WORKTREE_DIRECTORY}/")


def copy_as_utf8(worktree: Path) -> None:
    for module in source_modules(worktree):
        for path in (worktree / module / SOURCE_ROOT).rglob("*.java"):
            content = path.read_bytes()
            if content.isascii() or source_codec(content, path) == "utf-8":
                continue
            copy = utf8_copies(worktree) / path.relative_to(worktree)
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_text(read_source(path), encoding="utf-8")


class Prepared(TypedDict):
    run_id: str
    java: list[dict[str, Any]]
    worktrees: list[Assignment]


def prepare(repo: Path, targets: list[str]) -> Prepared:
    status = git(repo, "status", "--porcelain=v1", "--untracked-files=all")
    if status:
        preview = "；".join(status.splitlines()[:5])
        raise RequestError(f"建立工作樹前，主工作目錄必須乾淨：{preview}")
    ignore_worktrees(repo)
    # 不能發布時在這裡就停止，不要等測試寫完才發現開不了 PR。
    remote, base_branch = publish_target(repo)

    # 缺少 JDK 時在這裡就停止，不要等子代理寫完測試才發現無法驗證。
    modules = {name: find_module(repo, name) for name in targets}
    environments = {}
    for module in dict.fromkeys(modules.values()):
        build_root(repo, module)
        environments[module] = resolve_java(repo, run_command, module)

    head = git(repo, "rev-parse", "HEAD")
    root = repo / WORKTREE_DIRECTORY
    planned = [
        (target_class, *worktree_path(repo, target_class))
        for target_class in targets
    ]
    if planned:
        root.mkdir(parents=True, exist_ok=True)

    created: list[Path] = []
    try:
        for target_class, worktree, _ in planned:
            result = run_command(
                [
                    "git",
                    "-C",
                    str(repo),
                    "worktree",
                    "add",
                    "--detach",
                    "--quiet",
                    str(worktree),
                    head,
                ],
                cwd=repo,
                timeout=GIT_TIMEOUT_SECONDS,
                env=None,
            )
            if result.returncode != 0:
                remove_worktree(repo, worktree)
                raise command_error(result, f"無法建立 {target_class} 的工作樹")
            created.append(worktree)
        first = {modules[name]: (name, worktree) for name, worktree, _ in reversed(planned)}
        for module, (name, worktree) in first.items():
            probe_once(repo, head, worktree, module, name, environments[module])
    except Exception:
        for worktree in reversed(created):
            remove_worktree(repo, worktree)
        raise

    worktrees: list[Assignment] = [
        {
            "target_class": target_class,
            "worktree": relative,
            "test_file": candidate_file(modules[target_class], target_class).as_posix(),
        }
        for target_class, _, relative in planned
    ]
    run_id = uuid.uuid4().hex[:8]
    write_run(
        run_file(repo, run_id),
        {
            "base_commit": head,
            "worktrees": worktrees,
            "skipped": {},
            "pull_requests": [],
            "finished": False,
            "remote": remote,
            "base_branch": base_branch,
        },
    )
    return {"run_id": run_id, "java": [
            {"module": str(module), **java.summary()} for module, java in environments.items()
        ], "worktrees": worktrees}


def build_briefs(repo: Path, targets: list[dict[str, Any]]) -> dict[str, Brief]:
    """先檢查全部任務單，有問題就一次列出，還沒建立任何工作樹。"""
    include_rules = os.environ.get("UNIT_TEST_BRIEF", "").strip().lower() != "off"
    briefs: dict[str, Brief] = {}
    problems: list[str] = []
    for target in targets:
        name = target["target_class"]
        briefs[name], found = build_brief(
            repo,
            name,
            target["brief"],
            is_specification,
            location_problem,
            include_rules=include_rules,
        )
        problems += found
    refuse(problems)
    return briefs


def refuse(problems: list[str]) -> None:
    if problems:
        rest = len(problems) - MAXIMUM_PROBLEMS
        suffix = f"；另有 {rest} 個問題" if rest > 0 else ""
        raise RequestError("任務單有誤：" + "；".join(problems[:MAXIMUM_PROBLEMS]) + suffix)


def planned_test(entry: SkipEntry | TestEntry) -> TestEntry:
    if entry["action"] != "test":
        raise RequestError("只能準備計畫中決定要測的型別")
    return entry


def prepare_batch(
    repo: Path, targets: list[dict[str, Any]], unused_specs: list[dict[str, str]]
) -> dict[str, Any]:
    """只準備計畫中還沒做的型別，附上任務單，並記錄進度讓中斷後能繼續。"""
    names = [target["target_class"] for target in targets]
    if len(names) != len(set(names)):
        raise RequestError("target_class 不得重複")
    inventory = read_inventory(repo, git(repo, "rev-parse", "HEAD"))
    plan = read_plan(repo)
    waiting = pending(classify(repo, inventory, plan), plan)
    unplanned = [name for name in names if name not in waiting]
    if unplanned:
        raise RequestError(
            f"不在計畫的待辦清單，請先用 plan_unit_tests 排入：{'、'.join(unplanned)}"
        )
    briefs = build_briefs(repo, targets)
    unused, unreadable, problems = check_specs(repo, targets, unused_specs)
    refuse(problems)

    result = prepare(repo, names)
    for item in result["worktrees"]:
        name = item["target_class"]
        write_brief(repo / item["worktree"], briefs[name])
        copy_as_utf8(repo / item["worktree"])
        entry = planned_test(plan[name])
        entry["starts"] += 1
        entry["run_id"] = result["run_id"]
        entry["worktree"] = item["worktree"]
    write_plan(repo, plan)
    states = classify(repo, inventory, plan)
    path = run_file(repo, result["run_id"])
    run = read_run(path)
    if run is None:
        raise WorktreeError(f"找不到剛寫入的批次紀錄：{path.name}")
    run["skipped"] = skipped_reasons(states, names)
    run["unused_specs"] = unused
    run["unreadable_specs"] = unreadable
    write_run(path, run)
    write_report(repo, inventory, plan, states)
    # 這批剛派出，不算在剩下的數量；沒有回報的會在下次盤點時再出現。
    return {**result, "remaining": preview([name for name in waiting if name not in names])}


def main() -> int:
    install_signal_handlers()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    args = parser.parse_args()
    try:
        request = json.load(sys.stdin)
        result = prepare_batch(
            repo_root(args.repo), request["targets"], request["unused_specs"]
        )
        successful = True
    except (RequestError, JavaEnvironmentError, PlanError, WorktreeError, OSError, UnicodeError) as exc:
        result = {
            "status": "cancelled" if cancelled() else "preparation-failed",
            "message": str(exc),
        }
        successful = False
    except Exception as exc:  # noqa: BLE001 - CLI 邊界需回傳結構化錯誤
        result = {"status": "internal-error", "message": str(exc)}
        successful = False
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if successful else 3


if __name__ == "__main__":
    raise SystemExit(main())
