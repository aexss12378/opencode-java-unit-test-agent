"""找出一個類別多餘的舊測試，刪除後重新驗證，沒有少抓錯誤才開 Draft PR。

- `find`：建立工作樹、執行現有測試，列出多餘的測試和能取代它的測試。
- `remove`：只刪 `find` 列出、而且協調代理確認過的測試；少抓任何一個錯誤就放回去。
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from java_environment import JavaEnvironment, JavaEnvironmentError, resolve_java
from maven_layout import TEST_ROOT, candidate_file, find_module
from prepare_unit_test_workspaces import (
    ignore_worktrees,
    remove_worktree,
    repo_root,
    worktree_path,
)
from publish_unit_test import push_branch
from pull_request_platforms import PlatformError, select_publisher
from submit_unit_test import command_error, git, publish_target
from unit_test_mutation import Mutation, MutationError, branching_methods, run_pit
from unit_test_pr_body import plain
from unit_test_redundancy import (
    collect,
    culprits,
    killers,
    redundant,
    remove_tests,
    candidate_methods,
)
from unit_test_unrelated import generated_names
from unit_test_worktree import (
    GIT_TIMEOUT_SECONDS,
    WorktreeError,
    content_hash,
    git_directory,
    read_record,
    resolve_worktree,
    write_record,
)
from validate_unit_test import (
    JACOCO_XML,
    JAVA_TOOLS,
    MAVEN_TIMEOUT_SECONDS,
    RequestError,
    Target,
    cancelled,
    child_environment,
    install_signal_handlers,
    load_target,
    maven_test_environment,
    run_command,
    run_java_tool,
    run_maven_with_retries,
    surefire_failures,
    surefire_summary,
    target_source,
)

BRANCH_PREFIX = "opencode/unit-test-prune"
RECORD_NAME = "opencode-unit-test-prune.json"


def covered_classes(jacoco_report: Path, target_class: str) -> list[str]:
    """舊測試可能順便測到其他類別，刪除後那些類別也不能少抓錯誤。"""
    names = {
        owner.attrib["name"].replace("/", ".").partition("$")[0]
        for owner in ET.parse(jacoco_report).getroot().iter("class")
        for counter in owner.findall("counter")
        if counter.attrib["type"] == "INSTRUCTION" and int(counter.attrib["covered"]) > 0
    }
    return [target_class, *sorted(names - {target_class})]


def run_tests(target: Target, java: JavaEnvironment) -> str:
    """確認全部測試都有執行而且通過，回傳報告名稱。"""
    maven, problem = run_maven_with_retries(target, java)
    if cancelled():
        raise RequestError("工作已取消")
    if problem is not None:
        raise RequestError(f"下載或網路問題，無法執行測試：{problem}")
    if maven["exit_code"] != 0:
        failures = surefire_failures(target.project, target.candidate_class, target.target_class)
        names = "、".join(item["test"] for item in failures["failures"][:5])
        detail = f"沒有通過的測試：{names}" if names else maven["maven_errors"][-1_000:] or "逾時"
        raise RequestError(f"測試沒有全部通過，無法比較刪除前後。{detail}")
    summary = surefire_summary(target.project, target.candidate_class)
    if summary["executed"] == 0:
        raise RequestError("沒有執行到任何測試")
    return summary["reports"][0]


def mutate(target: Target, report: str, classes: list[str]) -> list[Mutation]:
    java_home, classpath, runner = maven_test_environment(target.project, report)
    exit_code, mutations = run_pit(
        target.worktree, target.project, classes, target.candidate_class, java_home, classpath, runner,
        branching_methods(target.project / JACOCO_XML, target.target_class),
        run_command, child_environment(), strict=True,
    )
    if exit_code != 0:
        raise RequestError("工作已取消" if cancelled() else "突變測試逾時，無法比較刪除前後")
    return mutations


def recorded_inputs(target: Target, report: str, source_encoding: str) -> list[list[str]]:
    """每個測試呼叫受測方法時的內容與結果：（方法編號、測試、內容的摘要）。"""
    java_home, classpath, runner = maven_test_environment(target.project, report)
    with tempfile.TemporaryDirectory(prefix="opencode-inputs-") as work:
        result = run_java_tool(
            java_home,
            "CombinationChecker",
            [
                target_source(target), target.candidate_class, classpath, work, str(runner),
                str(JAVA_TOOLS / "Recorder.java"), "inputs",
            ],
            cwd=target.worktree,
            timeout=MAVEN_TIMEOUT_SECONDS,
            source_encoding=source_encoding,
        )
    try:
        recorded = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RequestError(f"無法記錄測試傳入的內容：{result.stderr.strip()[-2_000:]}") from exc
    if "error" in recorded:
        raise RequestError(recorded["error"])
    inputs: list[list[str]] = recorded["inputs"]
    return inputs


def create_worktree(repo: Path, target_class: str) -> tuple[Path, str]:
    if git(repo, "status", "--porcelain=v1", "--untracked-files=all"):
        raise RequestError("主工作目錄有還沒提交的變更，請先提交或清掉")
    test = candidate_file(find_module(repo, target_class), target_class)
    if not (repo / test).is_file():
        raise RequestError(f"{target_class} 沒有既有的測試檔：{test}")
    ignore_worktrees(repo)
    worktree, relative = worktree_path(repo, target_class)
    worktree.parent.mkdir(parents=True, exist_ok=True)
    result = run_command(
        ["git", "-C", str(repo), "worktree", "add", "--detach", "--quiet", str(worktree), "HEAD"],
        cwd=repo, timeout=GIT_TIMEOUT_SECONDS, env=None,
    )
    if result.returncode != 0:
        remove_worktree(repo, worktree)
        raise command_error(result, "無法建立工作樹")
    return worktree, relative


def find(repo: Path, target_class: str) -> dict[str, Any]:
    # 開不了 PR 時在這裡就停止。
    remote, base_branch = publish_target(repo)
    select_publisher(repo, remote, run=run_command)
    worktree, relative = create_worktree(repo, target_class)
    try:
        target = load_target(repo, {"target_class": target_class, "worktree": relative})
        file = worktree / target.test_file
        content = file.read_bytes()
        try:
            generated = generated_names(content.decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise RequestError("測試檔不是 UTF-8，無法處理") from exc
        java = resolve_java(worktree, run_command, target.module)
        report = run_tests(target, java)
        classes = covered_classes(target.project / JACOCO_XML, target_class)
        inputs = recorded_inputs(target, report, java.settings.source_encoding)
        evidence = collect(mutate(target, report, classes), inputs)
    except BaseException:
        remove_worktree(repo, worktree)
        raise
    # 工具產生的那一段會整段更新，不刪也不拿來取代別的測試。
    methods = {
        item.name: item for item in candidate_methods(content) if item.name.partition("#")[2] not in generated
    }
    replaced = redundant(list(methods), set(methods), evidence)
    if not replaced:
        remove_worktree(repo, worktree)
        return {
            "status": "nothing-redundant",
            "message": f"檢查了 {len(methods)} 個測試，沒有多餘的。",
        }
    candidates = [
        {"test": test, "kept": kept, "faults": len(evidence.killed.get(test, ()))}
        for test, kept in replaced.items()
    ]
    write_record(
        git_directory(worktree) / RECORD_NAME,
        {
            "target_class": target_class,
            "test_sha256": content_hash(file),
            "tests": len(methods),
            "classes": classes,
            "candidates": candidates,
            "killers": {key: sorted(value) for key, value in evidence.killers.items()},
            "remote": remote,
            "base_branch": base_branch,
        },
    )
    return {
        "status": "redundant-found",
        "worktree": relative,
        "checked": len(methods),
        "candidates": [
            {**item, "code": methods[str(item["test"])].code} for item in candidates
        ],
        # 幾個測試常由同一個取代，程式碼只列一次。
        "kept_tests": {kept: methods[kept].code for kept in dict.fromkeys(replaced.values())},
    }


def confirmed(record: dict[str, Any], decisions: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    known = {item["test"]: item for item in record["candidates"]}
    decided = [item["test"] for item in decisions]
    if sorted(decided) != sorted(known):
        raise RequestError(
            f"每個列出的測試都要決定一次，不得多也不得少。列出的是：{'、'.join(known)}"
        )
    return {
        item["test"]: {**known[item["test"]], **item} for item in decisions if item["remove"]
    }


def remove_and_verify(
    target: Target, record: dict[str, Any], original: bytes, names: set[str]
) -> tuple[set[str], set[str]]:
    """刪除後重跑；少抓錯誤就把原因所在的測試放回去再驗，直到一個都沒少。"""
    java = resolve_java(target.worktree, run_command, target.module)
    file = target.worktree / target.test_file
    before = {key: set(value) for key, value in record["killers"].items()}
    shared = other_names(target)
    restored: set[str] = set()
    while names:
        file.write_bytes(remove_tests(original, names, shared))
        report = run_tests(target, java)
        back = culprits(before, killers(mutate(target, report, record["classes"])), names)
        if not back:
            break
        restored |= back
        names = names - back
    return names, restored


def other_names(target: Target) -> set[str]:
    """其他測試檔出現過的名稱；它們可能用到這個測試類別的靜態方法。"""
    root = target.project / TEST_ROOT
    own = target.worktree / target.test_file
    words: set[str] = set()
    for path in root.rglob("*.java"):
        if path != own:
            text = path.read_text(encoding="utf-8", errors="replace")
            if own.stem in text:
                words |= set(text.replace("#", " ").replace('"', " ").replace("(", " ").replace(".", " ").split())
    return words


def pull_request_body(
    record: dict[str, Any], removed: list[dict[str, Any]], kept: list[dict[str, Any]], restored: set[str]
) -> str:
    lines = [
        f"`{record['target_class']}` 原本有 {record['tests']} 個測試，刪掉 {len(removed)} 個多餘的。",
        "",
        f"刪除前抓得到的 {len(record['killers'])} 個故意改壞的地方，刪除後重跑，全部還抓得到。"
        "每個刪掉的測試，傳入的內容和得到的結果，留下的測試都出現過。",
        "",
        "## 刪掉的測試",
        "",
        "| 刪掉 | 留下 | 在驗證的規則 | 為什麼多餘 |",
        "| --- | --- | --- | --- |",
        *(
            f"| `{item['test'].lstrip('#')}` | `{item['kept'].lstrip('#')}` "
            f"| {plain(item['rule'])} | {plain(item['reason'])} |"
            for item in removed
        ),
    ]
    if kept or restored:
        lines += ["", "## 看起來多餘，但沒有刪", ""]
        lines += [f"- `{item['test'].lstrip('#')}`：{plain(item['reason'])}" for item in kept]
        lines += [f"- `{name.lstrip('#')}`：刪除後少抓了錯誤，已經放回" for name in sorted(restored)]
    lines += [
        "",
        "---",
        "「規則」和「為什麼多餘」由 AI 撰寫，請對照兩個測試的程式碼；數字與名稱由工具產生。",
        "工具看不出的差別：例外型別只驗證到父類別這類寬鬆的比對。",
        "",
    ]
    return "\n".join(lines)


def publish(
    repo: Path,
    worktree: Path,
    target: Target,
    record: dict[str, Any],
    removed: list[dict[str, Any]],
    kept: list[dict[str, Any]],
    restored: set[str],
) -> tuple[str, str]:
    name = target.target_class.rpartition(".")[2]
    branch = f"{BRANCH_PREFIX}/{worktree.name.rpartition('-')[0][:60]}-{uuid.uuid4().hex[:8]}"
    title = f"test: 刪掉 {name} 多餘的 {len(removed)} 個測試"
    publisher = select_publisher(repo, record["remote"], run=run_command)
    git(worktree, "switch", "--quiet", "-c", branch)
    git(
        worktree, "-c", "commit.gpgSign=false", "commit", "--quiet", "--only",
        "-m", title, "--", target.test_file, message="無法提交",
    )
    push_branch(worktree, record["remote"], branch)
    url = publisher.create_draft(
        worktree=worktree,
        base=record["base_branch"],
        head=branch,
        title=title,
        body=pull_request_body(record, removed, kept, restored),
    )
    return branch, url


def remove(repo: Path, relative: str, decisions: list[dict[str, Any]]) -> dict[str, Any]:
    worktree = resolve_worktree(repo, relative)
    record = read_record(git_directory(worktree) / RECORD_NAME)
    if record is None:
        raise RequestError("這個工作樹沒有檢查紀錄，請先用 find_redundant_unit_tests")
    target = load_target(repo, {"target_class": record["target_class"], "worktree": relative})
    file = worktree / target.test_file
    start = git(worktree, "rev-parse", "HEAD").strip()
    if content_hash(file) != record["test_sha256"]:
        raise RequestError("測試檔和檢查時不同，請重新檢查")
    chosen = confirmed(record, decisions)
    original = file.read_bytes()
    try:
        names, restored = remove_and_verify(target, record, original, set(chosen))
    except BaseException:
        file.write_bytes(original)
        raise
    if not names:
        remove_worktree(repo, worktree)
        return {
            "status": "nothing-removed",
            "restored": sorted(restored),
            "message": "沒有刪除任何測試。",
        }
    removed = [item for name, item in chosen.items() if name in names]
    try:
        branch, url = publish(
            repo, worktree, target, record, removed,
            [item for item in decisions if not item["remove"]], restored,
        )
    except BaseException:
        # 還原成檢查時的樣子，排除問題後才能用同一份結果重試。
        git(worktree, "reset", "--quiet", "--hard")
        git(worktree, "switch", "--quiet", "--detach", start)
        raise
    return {
        "status": "draft-pr-created",
        "pr_url": url,
        "branch": branch,
        "removed": [item["test"] for item in removed],
        "restored": sorted(restored),
    }


def main() -> int:
    install_signal_handlers()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    args = parser.parse_args()
    try:
        request = json.load(sys.stdin)
        repo = repo_root(args.repo)
        if "decisions" in request:
            result = remove(repo, request["worktree"], request["decisions"])
        else:
            result = find(repo, request["target_class"])
    except (
        RequestError, MutationError, JavaEnvironmentError, PlatformError, WorktreeError, OSError, UnicodeError,
    ) as exc:
        result = {"status": "cancelled" if cancelled() else "prune-failed", "message": str(exc)}
    except Exception as exc:  # noqa: BLE001 - CLI 邊界必須回傳有效 JSON
        result = {"status": "internal-error", "message": str(exc)}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] not in ("cancelled", "prune-failed", "internal-error") else 3


if __name__ == "__main__":
    raise SystemExit(main())
