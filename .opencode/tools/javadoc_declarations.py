"""找出 Java 檔案中可以寫 Javadoc 的宣告；寫入與驗證工具共用。"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath

import tree_sitter_java
from javadoc_worktree import JavadocError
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
        raise JavadocError(f"Java 檔案不是 UTF-8：{path}") from error
    root = Parser(Language(tree_sitter_java.language())).parse(source).root_node
    if root.has_error:
        raise JavadocError(f"Java 原始碼無法完整解析：{path}")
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


def detached_javadoc_lines(source: bytes, declarations: list[Declaration]) -> set[int]:
    """不屬於任何宣告的 `/** */` 所在的行，例如檔案開頭的授權聲明；代理沒有辦法修改這些註解。"""
    attached = {item.javadoc_start for item in declarations}
    root = Parser(Language(tree_sitter_java.language())).parse(source).root_node
    lines: set[int] = set()
    for node in walk(root):
        if (
            node.type == "block_comment"
            and source.startswith(b"/**", node.start_byte)
            and node.start_byte not in attached
        ):
            first = source.count(b"\n", 0, node.start_byte) + 1
            lines.update(range(first, first + source.count(b"\n", node.start_byte, node.end_byte) + 1))
    return lines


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
