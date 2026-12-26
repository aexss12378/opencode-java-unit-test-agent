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
import os
import re

import subprocess
import sys
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import tree_sitter_java
from java_environment import JavaEnvironmentError, maven_command, resolve_java
from javadoc_records import (
    BlockedDeclaration,
    CommandRun,
    FailedFile,
    Outcome,
    State,
    StyleViolation,
    Validation,
)
from javadoc_style import StyleError, check_style
from tree_sitter import Language, Node, Parser

TYPE_NODES = {
    "annotation_type_declaration",
    "class_declaration",
    "enum_declaration",
    "interface_declaration",
    "record_declaration",
}
MEMBER_NODES = {
    "annotation_type_element_declaration",
    "compact_constructor_declaration",
    "constant_declaration",
    "constructor_declaration",
    "field_declaration",
    "method_declaration",
}


# 回報給子代理的問題清單上限；修正後再次回報時會列出其餘項目。
MAX_PROBLEM_CHARACTERS = 4_000


class ValidationError(RuntimeError):
    pass


@dataclass(frozen=True)
class Declaration:
    kind: str
    name: str
    line: int
    start: int
    javadoc_start: int | None
    javadoc_end: int | None
    # 公開或保護，而且所屬型別也看得到；其他宣告的 Javadoc 不必符合規範。
    visible: bool

    @property
    def has_javadoc(self) -> bool:
        return self.javadoc_start is not None


def run_command(
    arguments: list[str],
    *,
    cwd: Path,
    timeout: int,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """回傳執行結果，由呼叫端判斷是否失敗；逾時的結束碼為 124。"""
    try:
        return subprocess.run(
            arguments,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            env=env,
        )
    except FileNotFoundError as error:
        raise ValidationError(f"找不到必要指令：{arguments[0]}") from error
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(arguments, 124, "", f"指令逾時：{' '.join(arguments)}")


def command(
    arguments: list[str],
    *,
    cwd: Path,
    message: str,
    timeout: int = 120,
    environment: dict[str, str] | None = None,
) -> str:
    result = run_command(arguments, cwd=cwd, timeout=timeout, env=environment)
    if result.returncode != 0:
        detail = (result.stdout + result.stderr).strip()[-4_000:]
        raise ValidationError(message + (f"：{detail}" if detail else ""))
    return result.stdout.strip()


def git(repo: Path, *arguments: str, message: str = "Git 指令失敗") -> str:
    return command(["git", "-C", str(repo), *arguments], cwd=repo, message=message)


def normalize_path(value: str) -> str:
    raw = value.strip().removeprefix("@")
    relative = PurePosixPath(raw)
    if (
        "\\" in raw
        or relative.is_absolute()
        or any(part in ("", ".", "..") for part in relative.parts)
    ):
        raise ValidationError("必須使用專案相對的正斜線路徑")
    return relative.as_posix()


def state_file(repo: Path, worktree: str) -> Path:
    parts = PurePosixPath(normalize_path(worktree)).parts
    if len(parts) != 2 or parts[0] != "javadoc-worktrees":
        raise ValidationError("worktree 格式不正確")
    common = Path(git(repo, "rev-parse", "--git-common-dir"))
    if not common.is_absolute():
        common = repo / common
    return common.resolve() / "opencode-javadoc" / f"{parts[1]}.json"


def load_state(repo: Path, worktree: str) -> State:
    path = state_file(repo, worktree)
    if not path.is_file():
        raise ValidationError("找不到 Javadoc 執行狀態")
    state: State = json.loads(path.read_text(encoding="utf-8"))
    if state["worktree"] != normalize_path(worktree):
        raise ValidationError("執行狀態與 worktree 不一致")
    return state


def save_state(repo: Path, state: State) -> None:
    destination = state_file(repo, state["worktree"])
    descriptor, temporary_name = tempfile.mkstemp(dir=destination.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(state, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def resolve_worktree(repo: Path, relative: str) -> Path:
    worktree = repo.joinpath(*PurePosixPath(relative).parts).resolve()
    if worktree.parent != (repo / "javadoc-worktrees").resolve() or not worktree.is_dir():
        raise ValidationError("Javadoc worktree 不存在或路徑不合法")
    return worktree


def git_blob(repo: Path, revision: str, path: str) -> bytes:
    result = subprocess.run(
        ["git", "-C", str(repo), "show", f"{revision}:{path}"],
        cwd=repo,
        capture_output=True,
        timeout=120,
        check=False,
    )
    if result.returncode != 0:
        raise ValidationError(f"無法讀取基準檔案：{path}")
    return result.stdout


def walk(node: Node) -> Iterable[Node]:
    yield node
    for child in node.named_children:
        yield from walk(child)


def text(node: Node | None, source: bytes) -> str:
    return "" if node is None else source[node.start_byte : node.end_byte].decode()


def modifiers(node: Node, source: bytes) -> str:
    return next(
        (text(child, source) for child in node.named_children if child.type == "modifiers"),
        "",
    )


def nearest_type(node: Node) -> Node | None:
    current = node.parent
    while current is not None:
        if current.type in TYPE_NODES:
            return current
        current = current.parent
    return None


def declaration_name(node: Node, source: bytes) -> str:
    name = node.child_by_field_name("name")
    if name is not None:
        return text(name, source)
    if node.type in ("field_declaration", "constant_declaration"):
        names = [
            text(item.child_by_field_name("name"), source)
            for item in walk(node)
            if item.type == "variable_declarator"
            and item.child_by_field_name("name") is not None
        ]
        if names:
            return ",".join(names)
    if node.type == "compact_constructor_declaration":
        parent = nearest_type(node)
        if parent is not None:
            return declaration_name(parent, source)
    value = text(node, source)
    if node.type == "package_declaration":
        return re.sub(r"^\s*package\s+|\s*;\s*$", "", value)
    if node.type == "module_declaration":
        match = re.search(r"\bmodule\s+([\w.]+)", value)
        return match.group(1) if match else "module"
    return node.type


def declaration_line(node: Node, source: bytes) -> int:
    target = node.child_by_field_name("name")
    if target is None and node.type in ("field_declaration", "constant_declaration"):
        target = next(
            (
                name
                for item in walk(node)
                if item.type == "variable_declarator"
                and (name := item.child_by_field_name("name")) is not None
            ),
            None,
        )
    # 不讀 start_point.row：tree-sitter 0.26.0 的 row 少算一次參考，
    # 行號超過 256 時會用到已釋放的記憶體，可能讓 Python 當掉。
    return source.count(b"\n", 0, (target or node).start_byte) + 1


def visible_type(node: Node, source: bytes) -> bool:
    parent_type = nearest_type(node)
    value = modifiers(node, source)
    if parent_type is None:
        return bool(re.search(r"\bpublic\b", value))
    parent = node.parent
    visible = (
        parent is not None
        and parent.type in ("annotation_type_body", "interface_body")
    ) or bool(re.search(r"\b(public|protected)\b", value))
    return visible and visible_type(parent_type, source)


def visible(node: Node, source: bytes) -> bool:
    if node.type in ("package_declaration", "module_declaration"):
        return True
    if node.type in TYPE_NODES:
        return visible_type(node, source)
    parent_type = nearest_type(node)
    if parent_type is None or not visible_type(parent_type, source):
        return False
    if node.type == "enum_constant":
        return True
    parent = node.parent
    value = modifiers(node, source)
    if parent is not None and parent.type in ("annotation_type_body", "interface_body"):
        return not bool(re.search(r"\bprivate\b", value))
    return bool(re.search(r"\b(public|protected)\b", value))


def scan(source: bytes, path: str) -> list[Declaration]:
    try:
        source.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValidationError(f"Java 檔案不是 UTF-8：{path}") from error
    root = Parser(Language(tree_sitter_java.language())).parse(source).root_node
    if root.has_error:
        raise ValidationError(f"Java 原始碼無法完整解析：{path}")
    filename = PurePosixPath(path).name
    declarations = []
    for node in walk(root):
        documentable = node.type in TYPE_NODES or node.type in MEMBER_NODES
        documentable |= (
            node.type == "enum_constant"
            and node.parent is not None
            and node.parent.type == "enum_body"
        )
        documentable |= node.type == "package_declaration" and filename == "package-info.java"
        documentable |= node.type == "module_declaration" and filename == "module-info.java"
        if not documentable:
            continue
        previous = node.prev_named_sibling
        javadoc_start = None
        javadoc_end = None
        if previous is not None and previous.type == "block_comment":
            raw = source[previous.start_byte : previous.end_byte]
            gap = source[previous.end_byte : node.start_byte]
            if raw.startswith(b"/**") and not gap.strip():
                javadoc_start = previous.start_byte
                javadoc_end = previous.end_byte
        declarations.append(
            Declaration(
                kind=node.type,
                name=declaration_name(node, source),
                line=declaration_line(node, source),
                start=node.start_byte,
                javadoc_start=javadoc_start,
                javadoc_end=javadoc_end,
                visible=visible(node, source),
            )
        )
    return declarations


def strip_javadocs(source: bytes, path: str) -> bytes:
    result = source
    ranges = {
        (item.javadoc_start, item.start)
        for item in scan(source, path)
        if item.has_javadoc
    }
    for start, end in sorted(ranges, reverse=True):
        assert start is not None
        result = result[:start] + result[end:]
    return result


def blocked_declarations(
    conflicts: list[Any], declarations: list[Declaration], path: str
) -> list[BlockedDeclaration]:
    """核對子代理回報的規格衝突，確認每一項都指向檔案中實際存在的宣告。"""
    identities = {(item.line, item.name) for item in declarations}
    report: list[BlockedDeclaration] = []
    for conflict in conflicts:
        if not isinstance(conflict, dict):
            raise ValidationError(f"{path} 的衝突宣告格式不正確")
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
            raise ValidationError(f"{path} 的衝突宣告缺少 line、name 或 reason")
        if (line, name) not in identities:
            raise ValidationError(f"{path} 找不到第 {line} 行宣告 {name}")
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


def check_source(
    worktree: Path, base_sha: str, path: str, conflicts: list[Any]
) -> tuple[list[Declaration], list[BlockedDeclaration]]:
    """確認檔案只改了 Javadoc，而且回報的規格衝突都指向實際存在的宣告。"""
    source = (worktree / path).read_bytes()
    declarations = scan(source, path)
    blocked = blocked_declarations(conflicts, declarations, path)
    if strip_javadocs(git_blob(worktree, base_sha, path), path) != strip_javadocs(
        source, path
    ):
        raise ValidationError(f"{path} 含 Javadoc 以外的變更")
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
    for violation in violations:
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
        except (ValidationError, OSError) as error:
            failed[path] = str(error)
    violations = check_style(worktree, list(checked), state["style_tool"], run_command)
    passed: dict[str, list[BlockedDeclaration]] = {}
    for path, (declarations, blocked) in checked.items():
        known = {(item["line"], item["name"]) for item in [*blocked, *unfinished.get(path, [])]}
        skipped = {
            index for index, item in enumerate(declarations) if (item.line, item.name) in known
        }
        problems = style_problems(
            (worktree / path).read_bytes(), declarations, skipped, violations.get(path, [])
        )
        if problems:
            failed[path] = f"{path} 的 Javadoc 不符合規範：\n{shorten(problems)}"
        else:
            passed[path] = blocked
    return passed, failed


def validate(repo: Path, payload: dict[str, Any]) -> dict[str, Any]:
    worktree_name = payload.get("worktree")
    if not isinstance(worktree_name, str):
        raise ValidationError("worktree 必須是字串")
    state = load_state(repo, worktree_name)
    # 沒有直接提供結果時，使用子代理以 submit_javadoc 回報的紀錄。
    results = payload.get("file_results", load_outcomes(repo, state))
    if not isinstance(results, list):
        raise ValidationError("file_results 必須是陣列")
    if state["status"] != "prepared":
        raise ValidationError("目前執行狀態不可驗證")
    worktree = resolve_worktree(repo, worktree_name)
    expected = set(state["files"])
    outcomes = {}
    for item in results:
        if not isinstance(item, dict):
            raise ValidationError("每個 file_result 都必須是物件")
        path, status = item.get("path"), item.get("status")
        if not isinstance(path, str) or path not in expected or path in outcomes:
            raise ValidationError("file_results 含未知或重複路徑")
        if status not in ("completed", "failed"):
            raise ValidationError("檔案狀態只能是 completed 或 failed")
        blocked = item.get("blocked_declarations", [])
        if not isinstance(blocked, list):
            raise ValidationError("blocked_declarations 必須是陣列")
        unfinished = item.get("unfinished_declarations", [])
        if not isinstance(unfinished, list):
            raise ValidationError("unfinished_declarations 必須是陣列")
        outcomes[path] = {
            "status": status,
            "message": str(item.get("message", "")),
            "blocked": blocked,
            "unfinished": unfinished,
        }
    if set(outcomes) != expected:
        raise ValidationError(f"尚未回報所有檔案：{sorted(expected - set(outcomes))[:10]}")

    failed: list[FailedFile] = []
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
            worktree, "diff", "--name-only", state["base_sha"], "--"
        ).splitlines()
        if line
    ]
    unexpected = [path for path in changed if path not in completed]
    if unexpected:
        raise ValidationError(f"發現範圍外變更：{unexpected[:10]}")
    git(
        worktree,
        "diff",
        "--check",
        state["base_sha"],
        "--",
        *changed,
        message="Git 差異格式檢查失敗",
    )

    java = resolve_java(worktree, run_command)
    environment = {**os.environ, "JAVA_HOME": str(java.home)}
    maven = [name.replace(f"{worktree}/", "./") for name in maven_command(worktree)]
    arguments = [*maven, "-B", "-DskipTests", "compile"]
    output = command(
        arguments,
        cwd=worktree,
        timeout=900,
        message="Maven 編譯失敗",
        environment=environment,
    )
    commands: list[CommandRun] = [{"name": "compile", "command": " ".join(arguments), "output": output[-2_000:]}]
    if any(
        "maven-javadoc-plugin" in pom.read_text(encoding="utf-8")
        for pom in worktree.rglob("pom.xml")
        if "target" not in pom.parts
    ):
        arguments = [*maven, "-B", "-DskipTests", "javadoc:javadoc"]
        output = command(
            arguments,
            cwd=worktree,
            timeout=900,
            message="Maven Javadoc 檢查失敗",
            environment=environment,
        )
        commands.append(
            {"name": "javadoc", "command": " ".join(arguments), "output": output[-2_000:]}
        )

    validation: Validation = {
        "changed_files": changed,
        "failed_files": failed,
        "blocked_declarations": blocked_report,
        "commands": commands,
    }
    java_note = java.summary().get("note")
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
            raise ValidationError("輸入必須是 JSON 物件")
        result = validate(arguments.repo.resolve(), payload)
    except (ValidationError, JavaEnvironmentError, StyleError, json.JSONDecodeError, OSError) as error:
        result = {"status": "rejected", "message": str(error)}
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
