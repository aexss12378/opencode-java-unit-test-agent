# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "tree-sitter==0.26.1",
#   "tree-sitter-java==0.23.5",
# ]
# ///

"""排除未完成檔案，驗證 Javadoc-only 差異與 Maven 編譯。"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from java_environment import JavaEnvironmentError
from javadoc_builds import BuildError, verify_builds
from javadoc_declarations import Declaration, detached_javadoc_lines, scan, strip_javadocs
from javadoc_records import (
    BlockedDeclaration,
    FailedFile,
    Outcome,
    ReportedConflict,
    State,
    StyleViolation,
    Validation,
)
from javadoc_rules import confirmed_rules, link_rules
from javadoc_style import StyleError, check_style
from javadoc_worktree import (
    JavadocError,
    git,
    git_blob,
    load_state,
    resolve_worktree,
    run_command,
    save_state,
    state_file,
)
from maven_layout import source_codec

# 回報給子代理的問題清單上限；修正後再次回報時會列出其餘項目。
MAX_PROBLEM_CHARACTERS = 4_000


def blocked_declarations(
    conflicts: list[Any], declarations: list[Declaration], path: str
) -> list[BlockedDeclaration]:
    """核對子代理回報的規格衝突，確認每一項都指向檔案中實際存在的宣告。"""
    identities = {(item.line, item.name) for item in declarations}
    report: list[BlockedDeclaration] = []
    for conflict in conflicts:
        if not isinstance(conflict, dict):
            raise JavadocError(f"{path} 的衝突宣告格式不正確")
        line, name, reason = (
            conflict.get("line"),
            conflict.get("name"),
            conflict.get("reason"),
        )
        if (
            not isinstance(line, int)
            or not isinstance(name, str)
            or not isinstance(reason, str)
            or not reason.strip()
        ):
            raise JavadocError(f"{path} 的衝突宣告缺少 line、name 或 reason")
        if (line, name) not in identities:
            raise JavadocError(f"{path} 找不到第 {line} 行宣告 {name}")
        report.append(
            {"path": path, "line": line, "name": name, "reason": reason.strip()}
        )
    return report


def outcome_file(repo: Path, state: State, path: str) -> Path:
    directory = state_file(repo, state["worktree"]).with_suffix("")
    return directory / f"{state['files'].index(path)}.json"


def load_outcomes(repo: Path, state: State) -> list[Outcome]:
    files = [outcome_file(repo, state, path) for path in state["files"]]
    return [json.loads(file.read_text(encoding="utf-8")) for file in files if file.is_file()]


def utf8_source(worktree: Path, path: str, content: bytes | None = None) -> bytes:
    """所有檢查都以 UTF-8 進行；content 省略時讀取目前的檔案。"""
    file = worktree / path
    content = file.read_bytes() if content is None else content
    codec = source_codec(content, file)
    try:
        return content.decode(codec).encode()
    except UnicodeError as error:
        raise JavadocError(f"無法以 {codec} 讀取 {path}") from error


def add_rule_links(
    worktree: Path, path: str, reported: list[BlockedDeclaration | ReportedConflict]
) -> None:
    """檢查通過後才加上規則連結；行號會往下移，已回報的宣告要跟著更新。"""
    file = worktree / path
    codec = source_codec(file.read_bytes(), file)
    source = utf8_source(worktree, path)
    updated = link_rules(source, path, confirmed_rules(worktree, path), codec)
    if updated == source:
        return
    lines = {
        (old.name, old.line): new.line
        for old, new in zip(scan(source, path), scan(updated, path), strict=True)
    }
    for item in reported:
        item["line"] = lines[item["name"], item["line"]]
    file.write_bytes(updated.decode().encode(codec))


def check_source(
    worktree: Path, base_sha: str, path: str, conflicts: list[Any]
) -> tuple[list[Declaration], list[BlockedDeclaration]]:
    """確認檔案只改了 Javadoc，而且回報的規格衝突都指向實際存在的宣告。"""
    source = utf8_source(worktree, path)
    declarations = scan(source, path)
    blocked = blocked_declarations(conflicts, declarations, path)
    if strip_javadocs(
        utf8_source(worktree, path, git_blob(worktree, base_sha, path)), path
    ) != strip_javadocs(
        source, path
    ):
        raise JavadocError(f"{path} 含 Javadoc 以外的變更")
    return declarations, blocked


def style_problems(
    source: bytes,
    declarations: list[Declaration],
    skipped: set[int],
    violations: list[StyleViolation],
    labels: list[Declaration] | None = None,
) -> str:
    """整理成「問題：宣告@行號」；略過看不到的宣告，以及 skipped 指定的宣告（以順序表示）。

    大檔案的子代理看到的是原始檔案，要用 labels 提供原始檔案的宣告，回報那裡的行號。
    """
    starts = sorted(
        (
            source.count(
                b"\n", 0, item.start if item.javadoc_start is None else item.javadoc_start
            )
            + 1,
            index,
        )
        for index, item in enumerate(declarations)
    )
    problems: dict[str, list[str]] = {}
    detached = detached_javadoc_lines(source, declarations)
    for violation in violations:
        # 同一行也可能有漏寫 Javadoc 的宣告，那種問題仍要回報。
        if violation["line"] in detached and not violation["check"].startswith("Missing"):
            continue
        owners = [index for line, index in starts if line <= violation["line"]]
        if not owners:
            problems.setdefault(violation["message"], []).append(f"第 {violation['line']} 行")
            continue
        index = owners[-1]
        if declarations[index].visible and index not in skipped:
            owner = (labels or declarations)[index]
            names = problems.setdefault(violation["message"], [])
            name = f"{owner.name}@{owner.line}"
            if name not in names:
                names.append(name)
    return "\n".join(
        f"- {message}（{len(names)} 個）：{'、'.join(names)}"
        for message, names in problems.items()
    )


def shorten(problems: str) -> str:
    if len(problems) <= MAX_PROBLEM_CHARACTERS:
        return problems
    return f"{problems[:MAX_PROBLEM_CHARACTERS]}…（其餘省略，修正後會再列出）"


def check_files(
    worktree: Path,
    state: State,
    conflicts: dict[str, list[Any]],
    unfinished: dict[str, list[Any]],
) -> tuple[dict[str, list[BlockedDeclaration]], dict[str, str]]:
    """逐檔檢查，回傳通過的檔案（附規格衝突）與沒通過的檔案（附原因）。

    unfinished 是大檔案裡已知沒寫完、會另外列出的宣告，不再算成漏寫。
    """
    checked: dict[str, tuple[list[Declaration], list[BlockedDeclaration]]] = {}
    failed: dict[str, str] = {}
    for path, reported in conflicts.items():
        try:
            checked[path] = check_source(worktree, state["base_sha"], path, reported)
        except (JavadocError, OSError) as error:
            failed[path] = str(error)
    # 檢查 UTF-8 的副本，Checkstyle 不必逐檔判斷編碼。
    with tempfile.TemporaryDirectory(prefix="opencode-javadoc-") as temporary:
        copies = Path(temporary).resolve()
        for path in checked:
            (copies / path).parent.mkdir(parents=True, exist_ok=True)
            (copies / path).write_bytes(utf8_source(worktree, path))
        violations = check_style(copies, list(checked), state["style_tool"], run_command)
    passed: dict[str, list[BlockedDeclaration]] = {}
    for path, (declarations, blocked) in checked.items():
        known = {(item["line"], item["name"]) for item in [*blocked, *unfinished.get(path, [])]}
        skipped = {
            index for index, item in enumerate(declarations) if (item.line, item.name) in known
        }
        problems = style_problems(
            utf8_source(worktree, path), declarations, skipped, violations.get(path, [])
        )
        if problems:
            failed[path] = f"{path} 的 Javadoc 不符合規範：\n{shorten(problems)}"
        else:
            passed[path] = blocked
    return passed, failed


def validate(repo: Path, payload: dict[str, Any]) -> dict[str, Any]:
    worktree_name = payload.get("worktree")
    if not isinstance(worktree_name, str):
        raise JavadocError("worktree 必須是字串")
    state = load_state(repo, worktree_name)
    # 沒有直接提供結果時，使用子代理以 submit_javadoc 回報的紀錄。
    results = payload.get("file_results", load_outcomes(repo, state))
    if not isinstance(results, list):
        raise JavadocError("file_results 必須是陣列")
    if state["status"] != "prepared":
        raise JavadocError("目前執行狀態不可驗證")
    worktree = resolve_worktree(repo, worktree_name)
    expected = set(state["files"])
    outcomes = {}
    for item in results:
        if not isinstance(item, dict):
            raise JavadocError("每個 file_result 都必須是物件")
        path, status = item.get("path"), item.get("status")
        if not isinstance(path, str) or path not in expected or path in outcomes:
            raise JavadocError("file_results 含未知或重複路徑")
        if status not in ("completed", "failed"):
            raise JavadocError("檔案狀態只能是 completed 或 failed")
        blocked = item.get("blocked_declarations", [])
        if not isinstance(blocked, list):
            raise JavadocError("blocked_declarations 必須是陣列")
        unfinished = item.get("unfinished_declarations", [])
        if not isinstance(unfinished, list):
            raise JavadocError("unfinished_declarations 必須是陣列")
        outcomes[path] = {
            "status": status,
            "message": str(item.get("message", "")),
            "blocked": blocked,
            "unfinished": unfinished,
        }
    if set(outcomes) != expected:
        raise JavadocError(f"尚未回報所有檔案：{sorted(expected - set(outcomes))[:10]}")

    failed: list[FailedFile] = [*state["skipped_files"]]
    blocked_report: list[BlockedDeclaration] = []
    completed: set[str] = set()

    def reject_file(path: str, reason: str) -> None:
        git(
            worktree,
            "restore",
            "--source",
            state["base_sha"],
            "--",
            path,
            message=f"無法還原未完成檔案：{path}",
        )
        failed.append({"path": path, "reason": reason})

    for path, outcome in outcomes.items():
        if outcome["status"] == "failed":
            reject_file(path, outcome["message"] or "逐檔子代理未完成")
    passed, problems = check_files(
        worktree,
        state,
        {
            path: outcome["blocked"]
            for path, outcome in outcomes.items()
            if outcome["status"] == "completed"
        },
        {path: outcome["unfinished"] for path, outcome in outcomes.items()},
    )
    for path, reason in problems.items():
        reject_file(path, f"檔案驗證失敗：{reason}")
    for path, file_blocked in passed.items():
        completed.add(path)
        add_rule_links(worktree, path, [*file_blocked, *outcomes[path]["unfinished"]])
        blocked_report.extend(file_blocked)
        # 大檔案有幾份沒完成時保留其餘內容，但要讓審查者知道缺了哪些。
        missing: dict[str, list[str]] = {}
        for item in outcomes[path]["unfinished"]:
            missing.setdefault(item["reason"], []).append(f"{item['name']}@{item['line']}")
        for reason, names in missing.items():
            failed.append(
                {"path": path, "reason": f"部分宣告沒寫完（{reason}），其餘已更新：{'、'.join(names)}"}
            )

    changed = [
        line
        for line in git(
            worktree, "-c", "core.quotePath=false", "diff", "--name-only", state["base_sha"], "--"
        ).splitlines()
        if line
    ]
    unexpected = [path for path in changed if path not in completed]
    if unexpected:
        raise JavadocError(f"發現範圍外變更：{unexpected[:10]}")
    git(
        worktree,
        "diff",
        "--check",
        state["base_sha"],
        "--",
        *changed,
        message="Git 差異格式檢查失敗",
    )

    commands = verify_builds(worktree, state["builds"], changed, run_command)
    validation: Validation = {
        "changed_files": changed,
        "failed_files": failed,
        "blocked_declarations": blocked_report,
        "commands": commands,
    }
    java_note = "；".join(
        dict.fromkeys(item["java_note"] for item in state["builds"] if item["java_note"])
    )
    if java_note:
        validation["java_note"] = java_note
    state["status"] = "validated"
    state["validation"] = validation
    save_state(repo, state)
    return {"status": "validated", **validation}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True, type=Path)
    arguments = parser.parse_args()
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise JavadocError("輸入必須是 JSON 物件")
        result = validate(arguments.repo.resolve(), payload)
    except (JavadocError, BuildError, JavaEnvironmentError, StyleError, json.JSONDecodeError, OSError) as error:
        result = {"status": "rejected", "message": str(error)}
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
