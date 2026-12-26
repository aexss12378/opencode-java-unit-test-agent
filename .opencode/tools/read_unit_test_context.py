# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "tree-sitter==0.26.1",
#   "tree-sitter-java==0.23.5",
# ]
# ///

"""整理撰寫單元測試需要的 Java 內容：受測類別給全文，相依類別只給測試會用到的部分。

環境變數 UNIT_TEST_CONTEXT=full 時，同一批類別全部給全文，供消融實驗比較。
每次讀取都記錄在工作樹專屬 Git 目錄的 opencode-unit-test-context.jsonl。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

import tree_sitter_java
from tree_sitter import Language, Node, Parser
from maven_layout import SOURCE_ROOT, find_module, read_source, source_modules
from unit_test_worktree import WorktreeError, resolve_worktree, validation_log

LANGUAGE = Language(tree_sitter_java.language())
CONTEXT_LOG_NAME = "opencode-unit-test-context.jsonl"
CLASS_NAME = re.compile(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*")
# OpenCode 會截斷超過 50 KB 的工具輸出，留一點空間給說明文字。
MAX_BYTES = 45_000
# 單一敘述比這短時，換成省略標記幾乎不會變小。
SHORT_BODY = 300

TYPE_NODES = {
    "annotation_type_declaration",
    "class_declaration",
    "enum_declaration",
    "interface_declaration",
    "record_declaration",
}
CONSTRUCTORS = {"constructor_declaration", "compact_constructor_declaration"}
SIMPLE_STATEMENTS = {"expression_statement", "return_statement", "throw_statement"}
# 這些類別由 Spring 建立，測試通常用替身，不必展開建構子需要的型別。
SPRING_BEANS = {
    "Component",
    "Configuration",
    "Controller",
    "Repository",
    "RestController",
    "Service",
}
# 這些 Lombok 註記會用欄位產生建構子或 builder。
LOMBOK_CONSTRUCTORS = {
    "AllArgsConstructor",
    "Builder",
    "Data",
    "RequiredArgsConstructor",
    "SuperBuilder",
    "Value",
}


# 不必寫出方法名稱也會執行到，例如字串串接、for-each 與 try-with-resources。
IMPLICIT_CALLS = {"close", "compareTo", "equals", "iterator", "toString"}


class ContextError(RuntimeError):
    """可安全回傳給代理的輸入錯誤。"""


def walk(node: Node) -> Iterator[Node]:
    yield node
    for child in node.named_children:
        yield from walk(child)


def text(node: Node | None) -> str:
    return "" if node is None else (node.text or b"").decode("utf-8", "replace")


def name_of(node: Node) -> str:
    if node.type == "compact_constructor_declaration":
        return enclosing_type(node)
    return text(node.child_by_field_name("name"))


def enclosing_type(node: Node) -> str:
    current = node.parent
    while current is not None and current.type not in TYPE_NODES:
        current = current.parent
    return "" if current is None else name_of(current)


def modifiers(node: Node) -> Node | None:
    return next((item for item in node.named_children if item.type == "modifiers"), None)


def annotation_names(node: Node) -> set[str]:
    found = modifiers(node)
    return {
        text(item.child_by_field_name("name")).rsplit(".", 1)[-1]
        for item in (found.named_children if found else [])
        if item.type in ("annotation", "marker_annotation")
    }


def calls(node: Node) -> set[str]:
    """節點內呼叫的方法名稱，包含方法參考，例如 `Money::amount`。"""
    names = set()
    for item in walk(node):
        if item.type == "method_invocation":
            names.add(name_of(item))
        elif item.type == "method_reference":
            names.add(text(item.children[-1]))
    return names


def identifiers(nodes: Iterable[Node]) -> set[str]:
    return {
        text(item)
        for node in nodes
        for item in walk(node)
        if item.type in ("identifier", "type_identifier")
    }


@dataclass
class JavaFile:
    name: str
    path: Path
    source: bytes = field(init=False)
    root: Node = field(init=False)

    def __post_init__(self) -> None:
        self.source = read_source(self.path).encode()
        self.root = Parser(LANGUAGE).parse(self.source).root_node

    @property
    def content(self) -> str:
        return self.source.decode("utf-8", "replace").strip()

    def types(self) -> list[Node]:
        return [item for item in walk(self.root) if item.type in TYPE_NODES]

    def methods(self) -> list[Node]:
        kinds = CONSTRUCTORS | {"method_declaration"}
        return [item for item in walk(self.root) if item.type in kinds]


class Project:
    def __init__(self, worktree: Path, target_module: PurePosixPath) -> None:
        # 受測類別所在的模組排最前面，其他模組有同名類別時以它為準。
        self.roots = [
            (worktree / module / SOURCE_ROOT).resolve()
            for module in sorted(
                source_modules(worktree), key=lambda module: module != target_module
            )
        ]
        self.files: dict[str, JavaFile] = {}

    def path_of(self, name: str) -> Path | None:
        relative = PurePosixPath(*name.split(".")).with_suffix(".java")
        return next(
            (
                root / relative
                for root in self.roots
                if (root / relative).is_file() and (root / relative).resolve().is_relative_to(root)
            ),
            None,
        )

    def locate(self, name: str) -> str | None:
        """回傳宣告此名稱的檔案類別全名；巢狀型別對應到外層類別。"""
        parts = name.split(".")
        for size in range(len(parts), 0, -1):
            if self.path_of(".".join(parts[:size])) is not None:
                return ".".join(parts[:size])
        return None

    def load(self, name: str) -> JavaFile:
        if name not in self.files:
            path = self.path_of(name)
            if path is None:
                raise ContextError(f"正式原始碼中找不到 {name}")
            self.files[name] = JavaFile(name, path)
        return self.files[name]

    def resolve(self, file: JavaFile, nodes: Iterable[Node]) -> list[str]:
        """找出這些節點提到的專案類別，依名稱排序。"""
        nodes = list(nodes)
        exact: dict[str, str] = {}
        packages = [file.name.rpartition(".")[0]]
        for item in file.root.named_children:
            if item.type != "import_declaration":
                continue
            imported = next(
                text(child)
                for child in item.named_children
                if child.type in ("scoped_identifier", "identifier")
            )
            if any(child.type == "asterisk" for child in item.named_children):
                packages.append(imported)
            else:
                exact[imported.rsplit(".", 1)[-1]] = imported
        found: set[str | None] = set()
        for name in identifiers(nodes):
            candidates = (
                [exact[name]]
                if name in exact
                else [f"{package}.{name}".lstrip(".") for package in packages]
            )
            found.update(filter(None, map(self.locate, candidates)))
        for node in nodes:
            for item in walk(node):
                if item.type in ("scoped_type_identifier", "field_access"):
                    qualified = re.sub(r"\s", "", text(item))
                    if CLASS_NAME.fullmatch(qualified):
                        found.add(self.locate(qualified))
        return sorted(name for name in found if name and name != file.name)


def types_to_construct(file: JavaFile, called: set[str]) -> list[Node]:
    """建立相依物件、使用其回傳值，或查看其繼承內容時，還會用到的宣告。"""
    nodes = []
    for declaration in file.types():
        for part in ("interfaces", "superclass"):
            nodes.append(declaration.child_by_field_name(part))
        nodes += [
            item for item in declaration.named_children if item.type == "extends_interfaces"
        ]
        marks = annotation_names(declaration)
        if marks & SPRING_BEANS:
            continue
        if declaration.type == "record_declaration":
            nodes.append(declaration.child_by_field_name("parameters"))
        body = declaration.child_by_field_name("body")
        for member in body.named_children if body else []:
            if member.type == "constructor_declaration":
                nodes.append(member.child_by_field_name("parameters"))
            elif member.type == "field_declaration" and marks & LOMBOK_CONSTRUCTORS:
                nodes.append(member.child_by_field_name("type"))
    nodes += [
        item.child_by_field_name("type")
        for item in file.methods()
        if item.type == "method_declaration" and name_of(item) in called
    ]
    return [item for item in nodes if item is not None]


def used_methods(target: JavaFile) -> set[str]:
    """受測類別呼叫的方法，加上它自己宣告的方法；後者的 Javadoc 可能寫在介面或父類別。"""
    return calls(target.root) | set(map(name_of, target.methods())) | IMPLICIT_CALLS


def superclasses(project: Project, target: JavaFile) -> set[str]:
    """專案內的父類別；繼承來的公開方法也是受測行為，所以要給全文。"""
    found: set[str] = set()
    pending = [target]
    while pending:
        file = pending.pop()
        nodes = [item.child_by_field_name("superclass") for item in file.types()]
        for name in project.resolve(file, filter(None, nodes)):
            if name not in found and name != target.name:
                found.add(name)
                pending.append(project.load(name))
    return found


def related_classes(project: Project, target: JavaFile) -> list[str]:
    """由近到遠列出相依類別：先是受測類別直接用到的，再是建立它們需要的。"""
    called = used_methods(target)
    declarations = [
        item for item in target.root.named_children if item.type != "import_declaration"
    ]
    queue = project.resolve(target, declarations)
    seen = {target.name, *queue}
    for name in queue:
        file = project.load(name)
        for found in project.resolve(file, types_to_construct(file, called)):
            if found not in seen:
                seen.add(found)
                queue.append(found)
    return queue


def needed_methods(file: JavaFile, called: set[str]) -> set[str]:
    """受測類別會執行到的方法名稱：直接呼叫的、建構子，以及它們在同檔案呼叫的方法。"""
    bodies: dict[str, set[str]] = {}
    pending = []
    for method in file.methods():
        bodies.setdefault(name_of(method), set()).update(calls(method))
        if method.type in CONSTRUCTORS or name_of(method) in called:
            pending.append(name_of(method))
    needed = set()
    while pending:
        name = pending.pop()
        if name in bodies and name not in needed:
            needed.add(name)
            pending += bodies[name]
    return needed


def is_short(body: Node) -> bool:
    statements = body.named_children
    return not statements or (
        len(statements) == 1
        and statements[0].type in SIMPLE_STATEMENTS
        and body.end_byte - body.start_byte <= SHORT_BODY
    )


def is_private(method: Node) -> bool:
    found = modifiers(method)
    return found is not None and any(item.type == "private" for item in found.children)


def leading_comments(node: Node) -> int:
    """回傳緊鄰在宣告前的註解起點；沒有註解時就是宣告本身的起點。"""
    previous = node.prev_sibling
    while previous is not None and previous.type in ("block_comment", "line_comment"):
        node, previous = previous, previous.prev_sibling
    return node.start_byte


def signature(method: Node) -> bytes:
    """單行簽名，不含 Javadoc 與 `@Override`；方法內容較長時註明省略的行數與例外。"""
    body = method.child_by_field_name("body")
    if body is None:
        end, suffix = method.end_byte, b""
    elif is_short(body):
        end, suffix = body.end_byte, b""
    else:
        thrown = sorted(
            {
                text(item.child_by_field_name("type"))
                for statement in walk(body)
                if statement.type == "throw_statement"
                for item in statement.named_children
                if item.type == "object_creation_expression"
            }
        )
        # 不用 start_point：tree-sitter 0.26.0 重複讀取它會讓 Python 當掉。
        lines = (body.text or b"").count(b"\n") + 1
        note = f"省略 {lines} 行" + (f"，會拋出 {'、'.join(thrown)}" if thrown else "")
        end, suffix = body.start_byte, f"{{ /* {note} */ }}".encode()
    head = (method.text or b"")[: end - method.start_byte]
    if b"//" not in head:
        head = re.sub(rb"\s+", b" ", head)
    return re.sub(rb"@Override\s+", b"", head) + suffix


def compact(file: JavaFile, called: set[str]) -> str:
    """只留測試會用到的內容。

    受測類別會執行到的方法、建構子、欄位、列舉值與型別說明原樣保留；
    其他方法只留單行簽名，私有方法移除。
    """
    if file.root.has_error:
        return file.content
    needed = needed_methods(file, called)
    cuts: list[tuple[int, int, bytes]] = []
    previous_end = 0
    for method in file.methods():
        if method.start_byte < previous_end or name_of(method) in needed:
            continue
        previous_end = method.end_byte
        replacement = b"" if is_private(method) else signature(method)
        cuts.append((leading_comments(method), method.end_byte, replacement))

    result = file.source
    for start, end, replacement in reversed(cuts):
        result = result[:start] + replacement + result[end:]
    # 檔頭的授權聲明與測試無關。
    package = next(
        (item for item in file.root.named_children if item.type == "package_declaration"),
        None,
    )
    if package is not None:
        result = result[package.start_byte :]
    return re.sub(r"\n(?:[ \t]*\r?\n)+", "\n\n", drop_unused_imports(result))


def drop_unused_imports(source: bytes) -> str:
    content = source.decode("utf-8", "replace")
    imports = re.compile(r"^import\s+(?:static\s+)?[\w.]+?\.(\w+|\*)\s*;[ \t]*\r?\n", re.M)
    rest = imports.sub("", content)

    def keep(match: re.Match[str]) -> str:
        used = match[1] == "*" or re.search(rf"\b{re.escape(match[1])}\b", rest)
        return match[0] if used else ""

    return imports.sub(keep, content).strip()


def build_context(project: Project, target: JavaFile, mode: str) -> str:
    called = used_methods(target)
    parents = superclasses(project, target)
    body = target.content
    note = "全文"
    if len(body.encode()) > MAX_BYTES:
        body = compact(target, set())
        note = "檔案過大，部分方法內容已省略"
    sections = [f"===== 受測類別 {target.name}（{note}）=====\n{body}"]
    used = len(sections[0].encode())
    unlisted = []
    for name in related_classes(project, target):
        file = project.load(name)
        complete = mode == "full" or name in parents
        content = file.content if complete else compact(file, called)
        section = f"===== 相依類別 {name} =====\n{content}"
        size = len(section.encode())
        if used + size > MAX_BYTES:
            unlisted.append(name)
            continue
        used += size
        sections.append(section)
    if unlisted:
        sections.append("===== 篇幅不足而未列出的相依類別 =====\n" + "\n".join(unlisted))
    sections.append(
        "需要被省略或未列出的內容時，再呼叫一次本工具並加上 "
        "`omitted`：`類別全名#方法名稱` 或 `類別全名`。不得猜測被省略的行為。"
    )
    return "\n\n".join(sections)


def read_omitted(project: Project, request: str) -> str:
    class_name, _, member = request.partition("#")
    located = project.locate(class_name)
    if located is None:
        raise ContextError(f"正式原始碼中找不到 {class_name}，請使用完整類別名稱")
    file = project.load(located)
    if not member:
        content = file.content
        if len(content.encode()) > MAX_BYTES:
            content = compact(file, set())
        return f"===== {located} =====\n{content}"
    methods = [item for item in file.methods() if name_of(item) == member]
    if not methods:
        names = "、".join(sorted({name_of(item) for item in file.methods()}))
        raise ContextError(f"{located} 沒有方法 {member}；可用的方法：{names or '無'}")
    return f"===== {located}#{member} =====\n" + "\n\n".join(map(text, methods))


def record(worktree: Path, entry: dict[str, Any]) -> None:
    entry = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), **entry}
    log = validation_log(worktree).with_name(CONTEXT_LOG_NAME)
    with log.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(entry, ensure_ascii=False) + "\n")


def read(repo: Path, payload: dict[str, Any], mode: str) -> str:
    target_class = payload["target_class"]
    omitted = payload.get("omitted") or None
    if mode not in ("compact", "full"):
        raise ContextError("UNIT_TEST_CONTEXT 只能是 compact 或 full")
    worktree = resolve_worktree(repo, payload["worktree"])
    names = [target_class, *(omitted.split("#", 1)[:1] if omitted else [])]
    if not all(CLASS_NAME.fullmatch(name) for name in names):
        raise ContextError("類別名稱格式不正確")

    entry = {"target_class": target_class, "mode": mode, "omitted": omitted}
    try:
        project = Project(worktree, find_module(worktree, target_class))
        if omitted:
            context = read_omitted(project, omitted)
        elif project.locate(target_class) == target_class:
            context = build_context(project, project.load(target_class), mode)
        else:
            raise ContextError(f"正式原始碼中找不到 {target_class}")
    except (ContextError, WorktreeError):
        record(worktree, {**entry, "ok": False, "bytes": 0})
        raise
    record(worktree, {**entry, "ok": True, "bytes": len(context.encode())})
    return context


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    args = parser.parse_args()
    repo = Path(args.repo).resolve()
    mode = os.environ.get("UNIT_TEST_CONTEXT") or "compact"
    try:
        result = {"context": read(repo, json.load(sys.stdin), mode)}
    except (ContextError, WorktreeError) as error:
        result = {"status": "context-failed", "message": str(error)}
    except Exception as error:  # noqa: BLE001 - CLI 邊界需回傳結構化錯誤
        result = {"status": "internal-error", "message": str(error)}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if "context" in result else 3


if __name__ == "__main__":
    raise SystemExit(main())
