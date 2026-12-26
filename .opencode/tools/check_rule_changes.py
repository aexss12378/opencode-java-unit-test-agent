"""把改動前的測試拿來跑改動後的程式，找出被改掉的規則，並確認留下了原因。

規則就是有 UT 編號的測試：標題寫規則，測試證明程式真的這樣做。舊測試在新程式上失敗，
代表行為變了，和測試後來有沒有被改掉無關。原因寫成 OpenSpec 的變更紀錄；OpenSpec 自己
只檢查格式，不會執行程式，也不會擋下沒寫原因的紀錄，所以由這支工具核對。
"""

from __future__ import annotations

import argparse
import json
import re
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Any, Literal, TypedDict

from check_unit_test_pull_request import CASE_ID, changed_files
from java_environment import (
    JavaEnvironment,
    JavaEnvironmentError,
    environment_problem,
    resolve_java,
)
from maven_layout import TEST_ROOT, class_path, project_directories, read_source
from submit_unit_test import git
from unit_test_worktree import WorktreeError, git_directory, write_record
from validate_unit_test import (
    RequestError,
    cancelled,
    clear_maven_outputs,
    executed_methods,
    install_signal_handlers,
    run_command,
    run_maven,
    surefire_failures,
    surefire_summary,
)

RECORD_NAME = "opencode-rule-changes.json"
PROPOSAL = re.compile(r"openspec/changes/.+/proposal\.md")
# 只改這些檔案時，程式的行為不會變。
WITHOUT_BEHAVIOR = re.compile(
    r"(?!.*src/main/)(?:.+/)?(?:src/test|docs|openspec)/|\.(?:claude|opencode|github)/"
)
TESTS = ":(glob)**/src/test/**"
PRODUCTION = (":(glob)**/src/main/**", ":(glob)**/pom.xml")
METHOD = re.compile(r"^\s*(?:(?:public|protected|private|final)\s+)*void\s+([\w$]+)\s*\(")
DISPLAY_NAME = re.compile(r'@DisplayName\(\s*"((?:[^"\\]|\\.)*)"\s*\)')
MAXIMUM_DIFF = 20_000

# 模組與測試類別；不同模組可能有同名的類別。
RuleClass = tuple[PurePosixPath, str]
Kind = Literal["changed", "removed", "not-compiled"]


class ChangedRule(TypedDict):
    # 例如 com.example.FooTest#rejects；整個測試檔編譯不過時只有類別名稱。
    rule: str
    kind: Kind
    before: str
    after: str | None
    problems: list[str]


class RuleChanges(TypedDict):
    base: str
    head: str
    rules: list[ChangedRule]


def rule_titles(source: str) -> dict[str, str]:
    """列出每個有 UT 編號的測試方法，以及寫在它上方的規則說明。"""
    titles: dict[str, str] = {}
    above: list[str] = []
    for line in source.splitlines():
        match = METHOD.match(line)
        if match is None:
            above = [] if not line.strip() or line.startswith("    }") else [*above, line]
            continue
        text = "\n".join(above)
        name = DISPLAY_NAME.search(text)
        comments = [part.strip().lstrip("/* ").strip() for part in above]
        title = name[1] if name else next(filter(CASE_ID.search, comments), "")
        if CASE_ID.search(text):
            titles[match[1]] = title or match[1]
        above = []
    return titles


def rules_in(worktree: Path) -> dict[RuleClass, dict[str, str]]:
    """每個測試類別 -> 測試方法 -> 規則說明。"""
    found = {}
    for directory in project_directories(worktree):
        root = directory / TEST_ROOT
        for file in sorted(root.rglob("*Test.java")):
            titles = rule_titles(read_source(file))
            if titles:
                module = PurePosixPath(directory.relative_to(worktree).as_posix())
                name = ".".join(file.relative_to(root).with_suffix("").parts)
                found[(module, name)] = titles
    return found


@contextmanager
def checkout(repo: Path, commit: str, tests_from: str | None = None) -> Iterator[Path]:
    """建立用完就刪的工作樹；`tests_from` 有值時，測試全部換成那個版本。"""
    with tempfile.TemporaryDirectory(prefix="rule-changes-") as directory:
        worktree = Path(directory).resolve() / "project"
        git(repo, "worktree", "add", "--quiet", "--detach", str(worktree), commit)
        try:
            if tests_from is not None:
                git(worktree, "rm", "-r", "--quiet", "--ignore-unmatch", "--", TESTS)
                git(worktree, "checkout", tests_from, "--", TESTS)
            yield worktree
        finally:
            run_command(
                ["git", "-C", str(repo), "worktree", "remove", "--force", str(worktree)],
                cwd=repo, timeout=120, env=None,
            )


def run_module(
    worktree: Path, module: PurePosixPath, names: list[str], java: JavaEnvironment
) -> tuple[dict[str, set[str]], list[str]]:
    """回傳每個類別沒通過的測試方法，以及無法編譯的類別。"""
    project = worktree / module
    rules = rules_in(worktree)
    remaining = list(names)
    broken: list[str] = []
    while remaining:
        clear_maven_outputs(project)
        maven = run_maven(worktree, ",".join(remaining), java, module)
        if cancelled():
            raise RequestError("工作已取消")
        if maven["timed_out"]:
            raise RequestError("執行改動前的測試逾時")
        failed: dict[str, set[str]] = {}
        executed = 0
        for name in remaining:
            failures = surefire_failures(project, name, name.removesuffix("Test"))["failures"]
            methods = {re.split(r"[^\w$]", item["test"], maxsplit=1)[0] for item in failures}
            summary = surefire_summary(project, name)
            executed += summary["executed"]
            # 執行到一半中斷時，沒跑到的測試不能當成通過。
            missing = set(rules[(module, name)]) - executed_methods(project, summary["reports"])
            if methods | missing:
                failed[name] = methods | missing
        if executed:
            return failed, broken
        errors = maven["maven_errors"]
        uncompiled = [
            name for name in remaining if (module / TEST_ROOT / class_path(name)).as_posix() in errors
        ]
        if not uncompiled:
            problem = environment_problem(maven["output"])
            raise RequestError(
                f"無法執行改動前的測試：{problem or errors[-2_000:] or maven['output'][-2_000:]}"
            )
        broken += uncompiled
        remaining = [name for name in remaining if name not in uncompiled]
    return {}, broken


def run_rules(
    worktree: Path, classes: list[RuleClass]
) -> tuple[dict[RuleClass, set[str]], list[RuleClass]]:
    """依模組執行；回傳每個類別沒通過的測試方法，以及無法編譯的類別。"""
    failed: dict[RuleClass, set[str]] = {}
    broken: list[RuleClass] = []
    for module in dict.fromkeys(module for module, _ in classes):
        names = [name for place, name in classes if place == module]
        if not (worktree / module / "pom.xml").is_file():
            # 整個模組被移除或搬走，舊測試沒有程式可以執行。
            broken += [(module, name) for name in names]
            continue
        java = resolve_java(worktree, run_command, module)
        module_failed, module_broken = run_module(worktree, module, names, java)
        failed |= {(module, name): methods for name, methods in module_failed.items()}
        broken += [(module, name) for name in module_broken]
    return failed, broken


def why(text: str) -> str:
    """取出變更紀錄的原因；註解不算內容。"""
    section = re.search(r"^## Why[ \t]*$(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    return re.sub(r"<!--.*?-->", "", section[1], flags=re.DOTALL).strip() if section else ""


def explained_rules(repo: Path, head: str, changes: list[tuple[str, str]]) -> set[str]:
    """這次改動新增、而且寫了原因的變更紀錄提到哪些規則；舊紀錄不能拿來抵用。"""
    explained: set[str] = set()
    for status, path in changes:
        if status == "A" and PROPOSAL.fullmatch(path):
            text = git(repo, "show", f"{head}:{path}")
            if why(text):
                explained |= set(re.findall(r"`([\w$.]+(?:#[\w$]+)?)`", text))
    return explained


def new_title(method: str, old: str, titles: dict[str, str]) -> str | None:
    """改名後的測試靠 UT 編號找回來。"""
    if method in titles:
        return titles[method]
    ids = set(CASE_ID.findall(old))
    return next((title for title in titles.values() if ids & set(CASE_ID.findall(title))), None)


def find_changes(repo: Path, base: str) -> RuleChanges:
    changes = changed_files(repo, base)
    head = git(repo, "rev-parse", "HEAD")
    start = git(repo, "merge-base", base, "HEAD")
    found: list[tuple[RuleClass, str | None, Kind, str]] = []
    with checkout(repo, start) as before, checkout(repo, head) as after:
        old, new = rules_in(before), rules_in(after)
        failed: dict[RuleClass, set[str]] = {}
        broken: list[RuleClass] = []
        if old and any(not WITHOUT_BEHAVIOR.match(path) for _, path in changes):
            with checkout(repo, head, tests_from=start) as mixed:
                failed, broken = run_rules(mixed, list(old))
            if failed:
                # 改動前就會失敗的測試，不是這次改掉的。
                already, _ = run_rules(before, list(failed))
                failed = {
                    key: methods - already.get(key, set()) for key, methods in failed.items()
                }
    kept = {title for titles in new.values() for title in titles.values()}
    for key, titles in old.items():
        if key in broken:
            found.append((key, None, "not-compiled", "整個測試檔無法和新的程式一起編譯"))
        for method, title in titles.items():
            if method in failed.get(key, ()):
                found.append((key, method, "changed", title))
            elif method not in new.get(key, {}) and title not in kept:
                found.append((key, method, "removed", title))

    explained = explained_rules(repo, head, changes)
    rules: list[ChangedRule] = []
    for key, changed_method, kind, title in found:
        rule = f"{key[1]}#{changed_method}" if changed_method else key[1]
        current = None
        if changed_method:
            current = new_title(changed_method, title, new.get(key, {}))
        problems = []
        if kind == "changed" and current == title:
            problems.append("程式的行為變了，但測試標題還是舊的規則")
        if rule not in explained:
            problems.append("沒有留下修改原因")
        rules.append(
            {"rule": rule, "kind": kind, "before": title, "after": current, "problems": problems}
        )
    return {"base": start, "head": head, "rules": rules}


def report(result: RuleChanges) -> str:
    if not result["rules"]:
        return "通過　沒有改到任何有測試保護的規則"
    lines = []
    for item in result["rules"]:
        lines.append(f"{'不通過' if item['problems'] else '通過'}　`{item['rule']}`")
        lines.append(f"  原本：{item['before']}")
        if item["kind"] != "not-compiled":
            lines.append(f"  現在：{item['after'] or '測試已移除'}")
        lines += [f"  {problem}" for problem in item["problems"]]
    if any(item["problems"] for item in result["rules"]):
        lines += [
            "",
            "如果不是故意改的，請把程式改回來。如果是故意的，先更新測試與標題並提交，"
            "再到 Claude Code 執行 /unit-test-why；不用 Claude Code 時，自己新增 "
            "openspec/changes/archive/<日期>-<名稱>/proposal.md，在「## Why」寫原因，"
            "並列出上面反引號內的名稱。",
        ]
    return "\n".join(lines)


def default_base(repo: Path) -> str:
    result = run_command(
        ["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
        cwd=repo, timeout=120, env=None,
    )
    if result.returncode != 0:
        raise RequestError("不知道要和哪個分支比較，請指定 base，例如 origin/main")
    return result.stdout.strip()


def record_file(repo: Path) -> Path:
    return git_directory(repo) / RECORD_NAME


def for_agent(repo: Path, base: str | None) -> dict[str, Any]:
    """供起草原因：只給還沒處理的規則、提交訊息與正式程式的差異。"""
    if git(repo, "status", "--porcelain", "--", *PRODUCTION, TESTS):
        raise RequestError("還有沒提交的修改，請先提交再檢查")
    result = find_changes(repo, base or default_base(repo))
    write_record(record_file(repo), result)
    pending = [item for item in result["rules"] if item["problems"]]
    if not pending:
        return {"status": "nothing-to-explain"}
    span = f"{result['base']}..{result['head']}"
    diff = git(repo, "diff", span, "--", *PRODUCTION)
    return {
        "status": "reason-needed",
        "rules": pending,
        "commits": git(repo, "log", "--format=%s%n%b", span),
        "diff": diff[:MAXIMUM_DIFF],
        "diff_truncated": len(diff) > MAXIMUM_DIFF,
    }


def main() -> int:
    install_signal_handlers()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    parser.add_argument("--base", help="PR 的目標分支，例如 origin/main")
    parser.add_argument("--json", action="store_true", help="輸出給起草原因的代理")
    args = parser.parse_args()
    repo = Path(args.repo).resolve()
    try:
        if args.json:
            print(json.dumps(for_agent(repo, args.base), ensure_ascii=False))
            return 0
        result = find_changes(repo, args.base or default_base(repo))
    except (RequestError, WorktreeError, JavaEnvironmentError, OSError) as exc:
        if args.json:
            print(json.dumps({"status": "check-failed", "message": str(exc)}, ensure_ascii=False))
        else:
            print(f"無法檢查：{exc}")
        return 1
    print(report(result))
    return 1 if any(item["problems"] for item in result["rules"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
