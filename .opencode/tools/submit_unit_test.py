"""把通過驗證的候選測試存成一個 commit，並記錄給工程師看的說明；不推送、不建立 PR。"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from unit_test_worktree import (
    GIT_TIMEOUT_SECONDS,
    WorktreeError,
    content_hash,
    read_submission,
    read_validations,
    write_submission,
)
from maven_layout import is_specification, read_source
from unit_test_brief import read_brief
from unit_test_records import (
    Assumption,
    Decision,
    PassedSubmission,
    StaticAnalysis,
    TestedRule,
    ValidationRecord,
)
from unit_test_rules import brief_rules
from unit_test_suspicions import analyze
from unit_test_survivors import (
    REJECTED,
    explained,
    explanation_problems,
    reviewed,
)
from unit_test_unrelated import generate, generated_names
from validate_unit_test import (
    RequestError,
    Target,
    cancelled,
    child_environment,
    executed_methods,
    install_signal_handlers,
    load_target,
    maven_test_environment,
    run_command,
    surefire_summary,
    target_source,
)

MAXIMUM_REPORTED_PROBLEMS = 10
LOCATION = re.compile(r"([^:#]+)(?::(\d+)(?:-(\d+))?|#([\w$]+))")
COMMENT_LINE = re.compile(r"\s*(?:\*|//|/\*)")


class ValidationRequiredError(RequestError):
    """目前的測試檔沒有對應的通過紀錄。"""


def command_error(result: subprocess.CompletedProcess[str], message: str) -> RequestError:
    detail = (result.stdout + result.stderr).strip()[-4_000:]
    return RequestError(message + (f"：{detail}" if detail else ""))


def git(repo: Path, *arguments: str, message: str = "Git 指令失敗") -> str:
    result = run_command(
        ["git", "-C", str(repo), *arguments], cwd=repo, timeout=GIT_TIMEOUT_SECONDS, env=None
    )
    if result.returncode != 0:
        raise command_error(result, message)
    return result.stdout.strip()


def publish_target(repo: Path) -> tuple[str, str]:
    """決定推送到哪個 remote、PR 要合併回哪個分支。

    雲端對話會從選定的分支另開一個沒有 upstream 的工作分支；這時改找和目前提交相同的遠端分支。
    """
    current = git(repo, "branch", "--show-current")
    tracked = "" if not current else git(
        repo, "for-each-ref", "--format=%(upstream:lstrip=2)", f"refs/heads/{current}"
    )
    if tracked:
        remote, separator, branch = tracked.partition("/")
        if not separator or not remote or not branch:
            raise RequestError(f"無法解析目前分支 upstream：{tracked}")
        return remote, branch

    remotes = git(repo, "remote").splitlines()
    remote = "origin" if "origin" in remotes else remotes[0] if len(remotes) == 1 else ""
    if not remote:
        raise RequestError("目前分支沒有 upstream，也沒有名為 origin 的 remote，無法決定 PR 要合併回哪裡")
    prefix = f"refs/remotes/{remote}/"
    branches = [
        ref.removeprefix(prefix)
        for ref in git(
            repo, "for-each-ref", "--points-at", "HEAD", "--format=%(refname)", prefix
        ).splitlines()
        if ref != f"{prefix}HEAD"
    ]
    # 雲端對話的工作分支可能已經推送過；真正的來源分支優先。
    others = [name for name in branches if name != current]
    if len(others) == 1:
        return remote, others[0]
    if others:
        # 雲端的 clone 沒有記錄預設分支，所以直接問遠端。
        answer = git(repo, "ls-remote", "--symref", remote, "HEAD", message="無法查詢遠端的預設分支")
        default = answer.partition("\t")[0].removeprefix("ref: refs/heads/")
        if default in others:
            return remote, default
    if not others and branches:
        return remote, current
    reason = (
        f"有多個遠端分支和目前提交相同：{'、'.join(others[:5])}"
        if others
        else "遠端也沒有分支和目前提交相同，可能還有沒推送的提交"
    )
    raise RequestError(
        f"目前分支沒有 upstream，{reason}。無法決定 PR 要合併回哪裡，"
        f"請先執行 git branch --set-upstream-to={remote}/<要合併回去的分支>"
    )


def class_validations(worktree: Path, target_class: str) -> list[ValidationRecord]:
    return [
        record
        for record in read_validations(worktree)
        if record["target_class"] == target_class
    ]


def passed_validation(worktree: Path, target_class: str, test_sha256: str) -> ValidationRecord:
    """回傳最新一次驗證紀錄；它必須通過，而且驗證的正是這份測試內容。

    只剩突變測試有改法沒抓到時也接受，由呼叫端檢查每一項的說明與確認。
    """
    validations = class_validations(worktree, target_class)
    if not validations:
        raise ValidationRequiredError("候選測試尚未經過 validate_unit_test 驗證")
    latest = validations[-1]
    if latest["status"] not in ("validation-passed", "mutation-survived"):
        raise ValidationRequiredError(f"最新一次驗證沒有通過：{latest['status']}")
    if latest["status"] == "mutation-survived" and not latest.get("mutation_survivors"):
        raise ValidationRequiredError("最新一次驗證沒有列出沒抓到的改法，必須重新驗證")
    if test_sha256 != latest["test_sha256"]:
        raise ValidationRequiredError("測試檔在驗證通過後又被修改，必須重新驗證")
    return latest


def declaration_line(lines: list[str], name: str) -> int | None:
    """找出方法或型別的宣告行；找不到宣告時回傳第一次出現的行。"""
    word = re.escape(name)
    declaration = re.compile(
        rf"(?:\b(?:class|record|enum|interface)\s+{word}\b"
        rf"|^\s*(?!return\b|new\b|throw\b|else\b)[\w$@<>\[\],.? ]*(?<![.\w$]){word}\s*\([^;]*$)"
    )
    for pattern in (declaration, re.compile(rf"(?<![\w$]){word}(?![\w$])")):
        for number, line in enumerate(lines, start=1):
            if not COMMENT_LINE.match(line) and pattern.search(line):
                return number
    return None


def resolve_location(worktree: Path, location: str) -> str:
    """把 `檔案#方法` 換成行號；子代理看到的程式內容沒有行號，由工具查才不會猜錯。"""
    match = LOCATION.fullmatch(location)
    if match is None or match[4] is None:
        return location
    path = worktree / match[1]
    lines = read_lines(path)
    return f"{match[1]}:{declaration_line(lines, match[4])}"


def read_lines(path: Path) -> list[str]:
    if path.suffix == ".java":
        return read_source(path).splitlines()
    return path.read_text(encoding="utf-8", errors="replace").splitlines()


def location_problem(worktree: Path, location: str) -> str | None:
    match = LOCATION.fullmatch(location)
    if match is None:
        return f"位置格式必須是 `相對路徑:行號`，Java 程式用 `相對路徑#方法名稱`：{location}"
    if match[1].endswith(".java") and match[4] is None:
        return f"Java 程式不要填行號，請改用 `相對路徑#方法名稱`：{location}"
    path = (worktree / match[1]).resolve()
    if not path.is_relative_to(worktree) or not path.is_file():
        return f"找不到檔案：{location}"
    lines = read_lines(path)
    if match[4] is not None:
        found = declaration_line(lines, match[4])
        return None if found else f"檔案裡沒有這個名稱：{location}"
    start = int(match[2])
    end = int(match[3] or start)
    if not 1 <= start <= end <= len(lines):
        return f"行號超出範圍（檔案共 {len(lines)} 行）：{location}"
    return None


def brief_entries(
    worktree: Path, rule_tests: dict[str, list[str]]
) -> tuple[list[TestedRule], list[Assumption]]:
    """任務單的規則已由驗證工具對應到測試，直接填入說明，不需要子代理重抄。"""
    rules: list[TestedRule] = []
    assumptions: list[Assumption] = []
    for rule_id, rule in brief_rules(read_brief(worktree)).items():
        tests = rule_tests.get(rule_id)
        if not tests:
            continue
        if rule["basis"] == "spec":
            rules.append({"rule": rule["rule"], "spec": rule["source"], "tests": tests})
        else:
            assumptions.append({"behavior": rule["rule"], "code": rule["source"], "tests": tests})
    return rules, assumptions


def report_problems(
    target: Target, data: dict[str, Any], rule_tests: dict[str, list[str]]
) -> list[str]:
    """檢查子代理提供的說明能否對應到真實的檔案、行號與已執行的測試。"""
    locations = [place for item in data["decisions"] for place in item["locations"]]
    if data["outcome"] == "blocked":
        problems = [] if data.get("blocked_reason") else ["blocked 必須填寫 blocked_reason"]
        listed: set[str] = set()
        linked: set[str] = set()
        executed: set[str] = set()
    else:
        entries = data["rules"] + data["assumptions"]
        locations += [item["spec"] for item in data["rules"]]
        locations += [item["code"] for item in data["assumptions"]]
        problems = [
            f"規格位置必須在專案或模組的 README*、docs/、openspec/specs/ 或 src/main/resources/，沒有規格的行為請改放 assumptions：{item['spec']}"
            for item in data["rules"]
            if not is_specification(item["spec"])
        ]
        linked = {name for names in rule_tests.values() for name in names}
        listed = {name for item in entries for name in item["tests"]}
        reports = surefire_summary(target.project, target.candidate_class)["reports"]
        content = (target.worktree / target.test_file).read_text(encoding="utf-8")
        executed = executed_methods(target.project, reports) - generated_names(content)
    problems += filter(
        None, (location_problem(target.worktree, place) for place in dict.fromkeys(locations))
    )
    problems += [f"沒有執行過這個測試方法：{name}" for name in sorted(listed - executed)]
    problems += [
        f"測試方法沒有對應任務單規則，也沒有列在 rules 或 assumptions：{name}"
        for name in sorted(executed - listed - linked)
    ]
    return problems


def commit_candidate(target: Target, *, amend: bool) -> str:
    """提交在 detached HEAD 上；分支由發布工具依功能建立。退回重做時取代原本的提交。"""
    changed = git(
        target.worktree, "status", "--porcelain=v1", "--untracked-files=all",
        "--", target.test_file,
    )
    if not changed:
        raise RequestError("測試檔和原本相同，沒有可以提交的變更")
    git(target.worktree, "add", "--", target.test_file, message="無法暫存候選測試")
    git(
        target.worktree,
        "-c", "commit.gpgSign=false",
        "commit", "--quiet", "--only", *(["--amend"] if amend else []),
        "-m", f"新增 {target.target_class} 單元測試",
        "--", target.test_file,
        message="無法建立候選測試提交",
    )
    return git(target.worktree, "rev-parse", "HEAD")


def invalid_report(problems: list[str]) -> dict[str, Any]:
    return {
        "status": "invalid-report",
        "message": "說明內容有誤，請修正後重新呼叫；不需要重新驗證測試。",
        "problems": problems[:MAXIMUM_REPORTED_PROBLEMS],
        "problem_count": len(problems),
    }


def returned_submission(worktree: Path) -> PassedSubmission | None:
    """協調代理退回、等子代理重做的提交；沒有提交過時為 None。"""
    previous = read_submission(worktree)
    if previous is None or previous["outcome"] != "passed":
        return None
    if not any(item.get("verdict") == REJECTED for item in reviewed(worktree, previous)):
        raise RequestError("這個類別已經提交過，不需要再次呼叫")
    return previous


def submit_blocked(target: Target, data: dict[str, Any]) -> dict[str, Any]:
    """停止的類別沒有收進 PR，規則與推測沒有核對過，不記錄。"""
    problems = report_problems(target, data, {})
    if problems:
        return invalid_report(problems)
    write_submission(
        target.worktree,
        {
            "outcome": "blocked",
            "decisions": resolved_decisions(target, data),
            "untested": data["untested"],
            "blocked_reason": data["blocked_reason"],
        },
    )
    return {
        "status": "blocked-recorded",
        "target_class": target.target_class,
        "worktree": target.relative_worktree,
    }


def resolved_decisions(target: Target, data: dict[str, Any]) -> list[Decision]:
    return [
        {
            "summary": item["summary"],
            "locations": [resolve_location(target.worktree, place) for place in item["locations"]],
        }
        for item in data["decisions"]
    ]


def kept_decisions(returned: PassedSubmission | None, decisions: list[Decision]) -> list[Decision]:
    """重做的子代理不知道前一次回報過什麼，所以由工具留著；位置相同時以新的說法為準。"""
    if returned is None:
        return decisions
    places = {frozenset(item["locations"]) for item in decisions}
    return [
        item for item in returned["decisions"] if frozenset(item["locations"]) not in places
    ] + decisions


def static_analysis(target: Target) -> StaticAnalysis:
    """通過驗證後才分析一次；沿用驗證時編譯好的類別。結果寫進 PR，不回傳給子代理。"""
    reports = surefire_summary(target.project, target.candidate_class)["reports"]
    try:
        java_home, classpath, _ = maven_test_environment(target.project, reports[0])
    except RequestError as exc:
        return {"findings": [], "problem": str(exc)}
    return analyze(
        target.project,
        target_source(target),
        target.target_class,
        java_home,
        classpath,
        run_command,
        child_environment(),
    )


def submit(target: Target, data: dict[str, Any]) -> dict[str, Any]:
    returned = returned_submission(target.worktree)
    if data["outcome"] == "blocked":
        return submit_blocked(target, data)

    test_file = target.worktree / target.test_file
    test_sha256 = content_hash(test_file) if test_file.is_file() else ""
    latest = passed_validation(target.worktree, target.target_class, test_sha256)
    if returned is not None and test_sha256 == returned["test_sha256"]:
        raise RequestError("協調代理退回的項目必須補測試並重新驗證；補不出來時改以 blocked 呼叫")
    rule_tests = latest["rule_tests"]
    survivors = latest.get("mutation_survivors", [])
    explanations = data.get("survivors", [])
    problems = report_problems(target, data, rule_tests)
    problems += explanation_problems(survivors, explanations)
    if problems:
        return invalid_report(problems)

    rules, assumptions = brief_entries(target.worktree, rule_tests)
    resolved: list[Assumption] = [
        {
            "behavior": item["behavior"],
            "code": resolve_location(target.worktree, item["code"]),
            "tests": item["tests"],
        }
        for item in assumptions + data["assumptions"]
    ]
    # 子代理常把任務單的規則換句話再寫一次；依據的位置和測試都相同就是同一條。
    briefed_rules = {(item["spec"], frozenset(item["tests"])) for item in rules}
    briefed = resolved[: len(assumptions)]
    briefed_code = {(item["code"], frozenset(item["tests"])) for item in briefed}
    submission: PassedSubmission = {
        "outcome": "passed",
        "decisions": kept_decisions(returned, resolved_decisions(target, data)),
        "rules": rules
        + [x for x in data["rules"] if (x["spec"], frozenset(x["tests"])) not in briefed_rules],
        "assumptions": briefed
        + [
            x for x in resolved[len(assumptions) :]
            if (x["code"], frozenset(x["tests"])) not in briefed_code
        ],
        "untested": data["untested"],
        "test_sha256": test_sha256,
        "survivors": explained(survivors, explanations),
        "commit_sha": commit_candidate(target, amend=returned is not None),
        "static_analysis": static_analysis(target),
    }
    try:
        submission["unrelated_fields"] = generate(target)
    except (RequestError, OSError, ValueError, ET.ParseError) as exc:
        # 這是額外的測試，產生不出來不影響已經通過驗證的測試；原因會寫在 PR。
        if cancelled():
            raise
        submission["unrelated_fields_problem"] = " ".join(str(exc).split())
    write_submission(target.worktree, submission)
    result = {
        "status": "test-committed",
        "target_class": target.target_class,
        "worktree": target.relative_worktree,
        "commit_sha": submission["commit_sha"],
    }
    if survivors:
        result["message"] = f"{len(survivors)} 個沒抓到的改法要等協調代理確認，還不能發布。"
    return result


def main() -> int:
    install_signal_handlers()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    args = parser.parse_args()
    try:
        data = json.load(sys.stdin)
        result = submit(load_target(Path(args.repo).resolve(), data), data)
    except (RequestError, WorktreeError, OSError, UnicodeError) as exc:
        if cancelled():
            status = "cancelled"
        elif isinstance(exc, ValidationRequiredError):
            status = "validation-required"
        else:
            status = "submission-failed"
        result = {"status": status, "message": str(exc)}
    except Exception as exc:  # noqa: BLE001 - CLI 邊界必須回傳有效 JSON
        result = {"status": "internal-error", "message": str(exc)}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] in ("test-committed", "blocked-recorded") else 3


if __name__ == "__main__":
    raise SystemExit(main())
