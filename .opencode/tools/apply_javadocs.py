# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "tree-sitter==0.26.1",
#   "tree-sitter-java==0.23.5",
# ]
# ///

"""對單一 Java 檔案原子新增或整段取代一批 Javadoc。"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

from javadoc_declarations import Declaration, scan, strip_javadocs
from javadoc_worktree import (
    JavadocError,
    git,
    git_blob,
    git_directory,
    load_state,
    normalize_path,
    resolve_worktree,
)
from maven_layout import source_codec


def primary_worktree(repo: Path) -> Path:
    directory = git_directory(repo)
    if directory.name != ".git" or not directory.is_dir():
        raise JavadocError("無法辨識主要 Git worktree")
    return directory.parent


def writable_worktree(repo: Path, relative: str) -> Path:
    """只允許從主要工作樹或目標工作樹執行，避免寫到別次執行的工作樹。"""
    root = primary_worktree(repo)
    worktree = resolve_worktree(root, relative)
    execution_root = Path(git(repo, "rev-parse", "--show-toplevel")).resolve()
    if execution_root not in (root.resolve(), worktree):
        raise JavadocError("寫入工具不是從主要 worktree 或目標 Javadoc worktree 執行")
    return worktree


def normalize_javadoc(value: str) -> str:
    body = value.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if not body.strip():
        raise JavadocError("Javadoc 內文不得為空")
    if "/**" in body or "*/" in body:
        raise JavadocError("Javadoc 只能提供內文，不得包含註解邊界")
    if any(re.match(r"^[ \t]*\*", line) for line in body.split("\n")):
        raise JavadocError("Javadoc 內文每行不得自行包含開頭星號")
    if "\x00" in body or re.search(r"\\u+", body):
        raise JavadocError("Javadoc 內文包含不安全字元")
    return body


def check_encoding(value: str, codec: str) -> None:
    try:
        value.encode(codec)
    except UnicodeEncodeError as error:
        character = value[error.start]
        raise JavadocError(
            f"專案的原始碼編碼（{codec}）沒有「{character}」這個字，"
            f"請改用其他寫法或 HTML 實體 &#x{ord(character):X};"
        ) from error


def indentation_at(source: bytes, offset: int) -> bytes:
    indentation = source[source.rfind(b"\n", 0, offset) + 1 : offset]
    if indentation.strip(b" \t"):
        raise JavadocError("宣告前含非縮排字元，無法安全寫入")
    return indentation


def render(indentation: bytes, body: str, newline: bytes) -> bytes:
    lines = [b"/**"]
    lines.extend(
        indentation + b" *" + (b" " + line.encode() if line else b"")
        for line in body.split("\n")
    )
    lines.append(indentation + b" */")
    return newline.join(lines)


def replace_javadocs(source: bytes, changes: list[tuple[Declaration, str]]) -> bytes:
    """新增或整段取代這些宣告的 Javadoc，其他內容不變。"""
    newline = b"\r\n" if b"\r\n" in source else b"\n"
    edits = []
    for declaration, body in changes:
        anchor = declaration.javadoc_start if declaration.has_javadoc else declaration.start
        assert anchor is not None
        indentation = indentation_at(source, anchor)
        replacement = render(indentation, normalize_javadoc(body), newline)
        if declaration.has_javadoc:
            assert declaration.javadoc_end is not None
            edits.append((anchor, declaration.javadoc_end, replacement))
        else:
            edits.append((declaration.start, declaration.start, replacement + newline + indentation))
    for start, end, replacement in sorted(edits, reverse=True):
        source = source[:start] + replacement + source[end:]
    return source


def apply(repo: Path, payload: dict[str, Any]) -> dict[str, Any]:
    worktree_name, path_value, changes = (
        payload.get("worktree"),
        payload.get("path"),
        payload.get("changes"),
    )
    if not isinstance(worktree_name, str) or not isinstance(path_value, str):
        raise JavadocError("worktree 與 path 必須是字串")
    if not isinstance(changes, list) or not changes:
        raise JavadocError("changes 必須是非空陣列")
    state = load_state(repo, worktree_name)
    path = normalize_path(path_value)
    if state["status"] != "prepared" or path not in state["files"]:
        raise JavadocError("此檔案不在可寫入範圍")
    worktree = writable_worktree(repo, worktree_name)
    source_path = worktree / path
    if source_path.is_symlink() or not source_path.is_file():
        raise JavadocError("目標 Java 檔案不存在或是符號連結")
    content = source_path.read_bytes()
    base = git_blob(worktree, state["base_sha"], path)
    codec = source_codec(content, source_path)
    try:
        source = content.decode(codec).encode()
        original = base.decode(source_codec(base, source_path)).encode()
    except UnicodeError as error:
        raise JavadocError(f"無法以 {codec} 讀取 {path}") from error
    if strip_javadocs(source, path) != strip_javadocs(original, path):
        raise JavadocError("檔案含 Javadoc 以外的變更")

    declarations = scan(source, path)
    replacements = []
    hidden: list[str] = []
    identities = set()
    for change in changes:
        if not isinstance(change, dict):
            raise JavadocError("每個 change 都必須是物件")
        line, name, body = change.get("line"), change.get("name"), change.get("javadoc")
        if not isinstance(line, int) or not isinstance(name, str) or not isinstance(body, str):
            raise JavadocError("每個 change 都必須提供 line、name 與 javadoc")
        if (line, name) in identities:
            raise JavadocError("同一批次不得重複指定同一宣告")
        identities.add((line, name))
        matches = [item for item in declarations if item.line == line and item.name == name]
        if len(matches) != 1:
            raise JavadocError(f"無法唯一找到第 {line} 行的宣告 {name}")
        if not matches[0].visible and not matches[0].has_javadoc:
            hidden.append(f"{name}@{line}")
            continue
        check_encoding(body, codec)
        replacements.append((matches[0], body))

    if hidden:
        raise JavadocError(
            "私人或套件可見、原本沒有 Javadoc 的宣告不用寫，整批都沒有寫入。"
            f"請移除後重送：{'、'.join(hidden)}"
        )

    updated = replace_javadocs(source, replacements)
    current = scan(updated, path)
    descriptor, temporary_name = tempfile.mkstemp(dir=source_path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            os.fchmod(stream.fileno(), source_path.stat().st_mode & 0o777)
            stream.write(updated.decode().encode(codec))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, source_path)
    finally:
        temporary.unlink(missing_ok=True)
    return {
        "status": "applied",
        "path": path,
        "changed": updated != source,
        "declarations": [
            {
                "kind": item.kind,
                "name": item.name,
                "line": item.line,
                "has_javadoc": item.has_javadoc,
            }
            for item in current
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True, type=Path)
    arguments = parser.parse_args()
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise JavadocError("輸入必須是 JSON 物件")
        result = apply(arguments.repo.resolve(), payload)
    except (JavadocError, json.JSONDecodeError, OSError) as error:
        result = {"status": "rejected", "message": str(error)}
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
