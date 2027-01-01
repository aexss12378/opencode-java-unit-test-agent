"""把同一次 /unit-test 通過驗證的提交依功能合併，整組重跑後各建立一個 Draft PR。"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path, PurePosixPath
from typing import Any

from java_environment import (
    JavaEnvironment,
    JavaEnvironmentError,
    environment_problem,
    resolve_java,
)
from maven_layout import (
    SOURCE_ROOT,
    candidate_file,
    find_module,
    is_source,
    python_codec,
)
from pull_request_platforms import (
    PlatformError,
    PullRequestPublisher,
    select_publisher,
)
from submit_unit_test import (
    class_validations,
    command_error,
    git,
    publish_target,
    passed_validation,
)
from unit_test_groups import OTHER, group_by_feature, split
from unit_test_marks import insert, mark_tests
from unit_test_survivors import (
    REJECTED,
    commit_lines,
    explanation_problems,
    label,
    reviewed,
)
from unit_test_records import PassedSubmission, PullRequest, Run
from unit_test_pr_body import ClassReport, pull_request_body, validation_status
from unit_test_worktree import (
    GIT_TIMEOUT_SECONDS,
    WORKTREE_DIRECTORY,
    WorktreeError,
    read_run,
    read_submission,
    resolve_worktree,
    run_file,
    write_run,
)
from validate_unit_test import (
    RequestError,
    cancelled,
    candidate_path,
    clear_maven_outputs,
    install_signal_handlers,
    run_command,
    run_maven,
    surefire_failures,
    surefire_summary,
)

BRANCH_PREFIX = "opencode/unit-test"
MAXIMUM_CLASSES_VARIABLE = "UNIT_TEST_MAX_CLASSES_PER_PR"
DEFAULT_MAXIMUM_CLASSES = 10
MAXIMUM_REASON_LENGTH = 300


def maximum_classes() -> int:
    value = os.environ.get(MAXIMUM_CLASSES_VARIABLE, "").strip()
    if not value:
        return DEFAULT_MAXIMUM_CLASSES
    if not value.isdecimal() or int(value) < 1:
        raise RequestError(f"{MAXIMUM_CLASSES_VARIABLE} 必須是大於 0 的整數：{value}")
    return int(value)


def verify_submission(
    worktree: Path, report: ClassReport, submission: PassedSubmission, base_commit: str
) -> None:
    """重新核對提交，合併流程不能繞過驗證。"""
    latest = passed_validation(worktree, report.target_class, submission["test_sha256"])
    problems = explanation_problems(
        latest.get("mutation_survivors", []), submission["survivors"]
    )
    if problems:
        raise RequestError("；".join(problems))
    commit = submission["commit_sha"]
    parents = git(worktree, "rev-list", "--parents", "-n", "1", commit).split()[1:]
    changed = git(
        worktree, "diff-tree", "--no-commit-id", "--name-only", "-r", "-z", commit
    ).rstrip("\0")
    if parents != [base_commit] or changed != candidate_path(worktree, report.target_class).as_posix():
        raise RequestError("提交內容不是只有這個類別的測試檔")


def load_report(repo: Path, target_class: str, relative: str, base_commit: str) -> ClassReport:
    """讀取一個類別的結果；不能收進 PR 時填入原因。"""
    report = ClassReport(target_class)
    try:
        worktree = resolve_worktree(repo, relative)
        report.validations = class_validations(worktree, target_class)
        submission = report.submission = read_submission(worktree)
        if submission is None:
            report.excluded_reason = f"子代理沒有回報結果（{validation_status(report)}）"
        elif submission["outcome"] == "blocked":
            report.excluded_reason = f"{submission['blocked_reason']}（{validation_status(report)}）"
        else:
            verify_submission(worktree, report, submission, base_commit)
            report.survivors = reviewed(worktree, submission)
            rejected = [item for item in report.survivors if item.get("verdict") == REJECTED]
            if rejected:
                report.excluded_reason = "沒抓到的改法理由不成立，還沒補測試：" + "；".join(
                    f"{label(item)}（{item['reason']}）" for item in rejected
                )
    except (RequestError, WorktreeError) as exc:
        if cancelled():
            raise
        report.excluded_reason = str(exc)
    return report


def project_classes(repo: Path, commit: str) -> list[str]:
    paths = git(repo, "ls-tree", "-r", "-z", "--name-only", commit).split("\0")
    return [
        ".".join(PurePosixPath(path.rpartition(f"{SOURCE_ROOT}/")[2]).with_suffix("").parts)
        for path in paths
        if is_source(path)
        and path.endswith(".java")
        and not path.endswith(("package-info.java", "module-info.java"))
    ]


def run_group_tests(
    worktree: Path,
    included: list[ClassReport],
    java: JavaEnvironment,
    module: PurePosixPath,
) -> tuple[int, dict[str, str]]:
    """重跑同一個模組的測試；回傳通過的測試數，以及放在一起就失敗的類別與原因。"""
    project = worktree / module
    clear_maven_outputs(project)
    maven = run_maven(
        worktree, ",".join(f"{item.target_class}Test" for item in included), java, module
    )
    if cancelled():
        raise RequestError("工作已取消")
    if maven["timed_out"]:
        raise RequestError("整組測試逾時")

    failures: dict[str, str] = {}
    tests = 0
    for item in included:
        candidate = f"{item.target_class}Test"
        failed = surefire_failures(project, candidate, item.target_class)["failures"]
        if failed:
            message = " ".join((failed[0]["message"] or failed[0]["kind"]).split())
            failures[item.target_class] = f"`{failed[0]['test']}` 失敗：{message}"
        elif maven["exit_code"] == 0:
            summary = surefire_summary(project, candidate)
            tests += summary["executed"]
            if summary["executed"] == 0 or summary["skipped"]:
                failures[item.target_class] = "測試沒有全部執行"
    if maven["exit_code"] != 0 and not failures:
        errors = maven["maven_errors"]
        for item in included:
            path = candidate_file(module, item.target_class).as_posix()
            line = next((line for line in errors.splitlines() if path in line), None)
            if line is not None:
                failures[item.target_class] = "無法編譯：" + line.partition(path)[2].lstrip(":")
        if not failures:
            problem = environment_problem(maven["output"])
            if problem is not None:
                raise RequestError(f"下載或網路問題，無法重跑整組測試：{problem}")
            raise RequestError(f"整組測試失敗，無法判斷是哪個類別造成：{errors[-1_000:]}")
    return tests, {
        name: f"和同組其他測試放在一起時，{reason}"[:MAXIMUM_REASON_LENGTH]
        for name, reason in failures.items()
    }


def add_unrelated_tests(report: ClassReport, content: bytes, *, ascii_only: bool) -> bytes:
    generated = report.passed.get("unrelated_fields")
    if report.unrelated_problem is None:
        report.unrelated_problem = report.passed.get("unrelated_fields_problem")
    if generated is None or not generated["tests"] or report.unrelated_problem is not None:
        return content
    try:
        return insert(content, f"{report.name}Test", generated, ascii_only=ascii_only)
    except RequestError as exc:
        report.unrelated_problem = str(exc)
        return content


def pick_commit(
    worktree: Path, report: ClassReport, module: PurePosixPath, java: JavaEnvironment
) -> None:
    """收進一個類別的提交，並標出哪些測試是照程式推測的。

    標記只加在合併後的提交：工作樹裡的測試檔要和驗證過的內容相同，退回重做時才能核對。
    """
    unsigned = ("-c", "commit.gpgSign=false")
    git(
        worktree, *unsigned, "cherry-pick", report.passed["commit_sha"],
        message="無法合併測試提交",
    )
    path = candidate_file(module, report.target_class)
    file = worktree / path
    original = file.read_bytes()
    ascii_only = python_codec(java.settings.source_encoding) != "utf-8"
    marked, report.unmarked = mark_tests(
        original,
        report.passed,
        ascii_only=ascii_only,
    )
    marked = add_unrelated_tests(report, marked, ascii_only=ascii_only)
    if marked == original and not report.survivors:
        return
    file.write_bytes(marked)
    message = ["--no-edit"]
    if report.survivors:
        message = [
            "-m",
            "\n".join(
                [
                    f"新增 {report.target_class} 單元測試",
                    "",
                    "突變測試沒抓到、已由協調代理逐項確認的改法（CI 依此核對）：",
                    "",
                    *commit_lines(report.survivors),
                ]
            ),
        ]
    git(
        worktree, *unsigned, "commit", "--quiet", "--amend", *message, "--", path.as_posix(),
        message="無法記錄標記或確認過的改法",
    )


def combine(worktree: Path, base_commit: str, included: list[ClassReport]) -> int:
    """逐一收進提交並整組重跑；失敗的類別移出後再跑，直到剩下的全部通過。"""
    environments: dict[PurePosixPath, JavaEnvironment] = {}
    while remaining := [item for item in included if not item.excluded_reason]:
        git(worktree, "reset", "--quiet", "--hard", base_commit)
        modules: dict[PurePosixPath, list[ClassReport]] = {}
        for item in remaining:
            module = find_module(worktree, item.target_class)
            if module not in environments:
                environments[module] = resolve_java(worktree, run_command, module)
            pick_commit(worktree, item, module, environments[module])
            modules.setdefault(module, []).append(item)
        tests = 0
        failures: dict[str, str] = {}
        for module, members in modules.items():
            executed, failed = run_group_tests(worktree, members, environments[module], module)
            tests += executed
            failures |= failed
        if not failures:
            return tests
        for item in remaining:
            reason = failures.get(item.target_class)
            generated = item.passed.get("unrelated_fields")
            if reason and generated and generated["tests"] and item.unrelated_problem is None:
                # 先拿掉工具另外產生的測試再試一次，不要連累已經通過驗證的測試。
                item.unrelated_problem = f"加上後沒有通過：{reason}"
            else:
                item.excluded_reason = reason
    return 0


def unused_name(repo: Path, name: str) -> str:
    """重跑或同功能拆成多個 PR 時，在名稱後面加上編號。"""
    number = 1
    while True:
        candidate = name if number == 1 else f"{name}-{number}"
        branches = git(repo, "branch", "--list", f"{BRANCH_PREFIX}/{candidate}")
        if not branches and not (repo / WORKTREE_DIRECTORY / candidate).exists():
            return candidate
        number += 1


def push_branch(worktree: Path, remote: str, branch: str) -> None:
    result = run_command(
        ["git", "-C", str(worktree), "push", "--set-upstream", remote, branch],
        cwd=worktree,
        timeout=GIT_TIMEOUT_SECONDS,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )
    if result.returncode != 0:
        raise command_error(result, f"無法推送分支 {branch}")


def publish_group(
    repo: Path,
    run_id: str,
    run: Run,
    label: str,
    feature: str,
    members: list[ClassReport],
    publisher: PullRequestPublisher,
    remote: str,
    base_branch: str,
) -> PullRequest:
    slug = re.sub(r"[^a-z0-9]+", "-", feature).strip("-") or "group"
    name = unused_name(repo, f"{slug}-{run_id}")
    branch = f"{BRANCH_PREFIX}/{name}"
    worktree = repo / WORKTREE_DIRECTORY / name
    git(
        repo, "worktree", "add", "--quiet", "-b", branch, str(worktree), run["base_commit"],
        message=f"無法建立 {label} 的合併工作樹",
    )
    result: PullRequest = {"feature": label, "status": "publication-failed", "classes": []}
    pushed = False
    try:
        tests = combine(
            worktree, run["base_commit"], [item for item in members if not item.excluded_reason]
        )
        included = [item for item in members if not item.excluded_reason]
        if included:
            push_branch(worktree, remote, branch)
            pushed = True
            result["pr_url"] = publisher.create_draft(
                worktree=worktree,
                base=base_branch,
                head=branch,
                title=f"test: 新增 {label} 單元測試（{len(included)} 個類別）",
                body=pull_request_body(
                    included,
                    [item for item in members if item.excluded_reason],
                    run["skipped"],
                    tests,
                    publisher.description_limit,
                    run.get("unused_specs", []),
                    run.get("unreadable_specs", []),
                ),
            )
            result["status"] = "draft-pr-created"
        else:
            result["status"] = "no-class-left"
            result["message"] = "整組重跑後沒有可以發布的類別"
    except (RequestError, PlatformError, WorktreeError, JavaEnvironmentError, OSError) as exc:
        if cancelled():
            raise
        result["status"] = "publication-failed"
        result["message"] = str(exc)
    finally:
        # 還沒推送就停止時不留下空的分支；推送後失敗則保留，供人工核對。
        if not pushed:
            discard_group(repo, worktree, branch)
    if pushed:
        result["branch"] = branch
        result["worktree"] = worktree.relative_to(repo).as_posix()
    result["classes"] = [item.target_class for item in members if not item.excluded_reason]
    return result


def discard_group(repo: Path, worktree: Path, branch: str) -> None:
    for arguments in (
        ("worktree", "remove", "--force", str(worktree)),
        ("branch", "-D", "--quiet", branch),
    ):
        run_command(["git", "-C", str(repo), *arguments], cwd=repo, timeout=GIT_TIMEOUT_SECONDS, env=None)


def publish(repo: Path, run_id: str) -> dict[str, Any]:
    manifest = run_file(repo, run_id)
    run = read_run(manifest)
    if run is None:
        raise RequestError(f"找不到 run_id：{run_id}")
    size = maximum_classes()
    # 舊版紀錄沒有這兩個欄位。
    if "remote" not in run or "base_branch" not in run:
        run["remote"], run["base_branch"] = publish_target(repo)
    remote, base_branch = run["remote"], run["base_branch"]
    publisher = select_publisher(repo, remote, run=run_command)
    publisher.check_ready(repo)

    # 重新呼叫時，已經在 PR 裡的類別不再處理。
    published = {name for item in run["pull_requests"] for name in item["classes"]}
    reports = {
        item["target_class"]: load_report(
            repo, item["target_class"], item["worktree"], run["base_commit"]
        )
        for item in run["worktrees"]
        if item["target_class"] not in published
    }
    pending = [
        f"{item.target_class} {survivor['id']}"
        for item in reports.values()
        if not item.excluded_reason
        for survivor in item.survivors
        if "verdict" not in survivor
    ]
    if pending:
        return {
            "status": "survivors-not-reviewed",
            "message": "還有沒抓到的改法沒有確認，這次沒有發布任何類別。"
            "先用 review_unit_test_survivors 逐項判斷，再重新呼叫。",
            "pending": pending,
        }
    results: list[PullRequest] = []
    unreported = dict(reports)
    groups = group_by_feature(reports, project_classes(repo, run["base_commit"]))
    for feature, names in groups.items():
        ready = [name for name in names if not reports[name].excluded_reason]
        parts = split(ready, size)
        excluded = [reports[name] for name in names if reports[name].excluded_reason]
        for number, part in enumerate(parts, start=1):
            label = "其他" if feature == OTHER else feature
            if len(parts) > 1:
                label += f"（{number}/{len(parts)}）"
            # 沒通過的類別只列在該功能的第一個 PR。
            members = [reports[name] for name in part] + (excluded if number == 1 else [])
            result = publish_group(
                repo, run_id, run, label, feature, members, publisher, remote, base_branch
            )
            results.append(result)
            if result["status"] == "draft-pr-created":
                run["pull_requests"].append(result)
                write_run(manifest, run)
                for item in members:
                    unreported.pop(item.target_class)

    failed = any(item["status"] != "draft-pr-created" for item in results)
    # 走到這裡就不再主動補發；中途中斷的批次會在下次執行時繼續。
    run["finished"] = True
    write_run(manifest, run)
    return {
        "status": "publication-incomplete"
        if failed
        else ("draft-prs-created" if results else "nothing-to-publish"),
        "platform": publisher.name,
        "pull_requests": results,
        "not_included": [
            {"target_class": item.target_class, "reason": item.excluded_reason}
            for item in reports.values()
            if item.excluded_reason
        ],
        # 協調代理據此修正下一批任務單。
        "rule_issues": [
            {"target_class": item.target_class, **issue}
            for item in reports.values()
            for issue in item.rule_issues
        ],
        # 沒有任何 PR 可以列出這些問題，必須由協調代理轉告。
        "decisions_without_pr": [
            {"target_class": item.target_class, **decision}
            for item in unreported.values()
            for decision in item.decisions
        ],
    }


def main() -> int:
    install_signal_handlers()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    args = parser.parse_args()
    try:
        result = publish(Path(args.repo).resolve(), json.load(sys.stdin)["run_id"])
    except (RequestError, WorktreeError, PlatformError, OSError, UnicodeError) as exc:
        result = {
            "status": "cancelled" if cancelled() else "publication-failed",
            "message": str(exc),
        }
    except Exception as exc:  # noqa: BLE001 - CLI 邊界必須回傳有效 JSON
        result = {"status": "internal-error", "message": str(exc)}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] in ("draft-prs-created", "nothing-to-publish") else 3


if __name__ == "__main__":
    raise SystemExit(main())
