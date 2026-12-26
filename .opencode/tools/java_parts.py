"""把太大的 Java 檔案依成員之間的關係切成幾份，每份一次就能讀完。

只看同一個檔案裡的關係，所以用名稱與參數數量比對就夠，不必像 javac 那樣先備齊相依套件。
比對錯時只會多讀或分到不同份，不會漏掉成員。
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from itertools import pairwise

import tree_sitter_java
from tree_sitter import Language, Node, Parser

LANGUAGE = Language(tree_sitter_java.language())
# Claude Code 單次工具結果的上限是 50,000 個字元與 25,000 個 token，超過就改存成檔案，
# 子代理要自己分段讀。Haiku 5.5 的單次請求超過 100,000 個 token 時單價是 5 倍，遠早於自動壓縮；
# 一份原始碼最多佔四分之一，其餘留給查證、撰寫與修正。
MAX_CHARACTERS = 50_000

TYPES = {
    "annotation_type_declaration",
    "class_declaration",
    "enum_declaration",
    "interface_declaration",
    "record_declaration",
}
MEMBERS = {
    "annotation_type_element_declaration",
    "compact_constructor_declaration",
    "constant_declaration",
    "constructor_declaration",
    "enum_constant",
    "field_declaration",
    "method_declaration",
    "static_initializer",
    "block",
}
CONSTRUCTORS = {"compact_constructor_declaration", "constructor_declaration"}
FIELDS = {"constant_declaration", "enum_constant", "field_declaration"}


def size(text: str) -> int:
    """以字元上限為單位的大小；中文等字元約 1 個 token，是英文與程式碼的兩倍以上。"""
    return len(text) + sum(not character.isascii() for character in text)


@dataclass
class Member:
    """型別的一個成員，或型別本身（只算到大括號之前）。"""

    kind: str
    names: tuple[str, ...]
    owner: int | None
    # 宣告本身的開頭，不含前面的註解。
    start: int
    # 名稱所在的行，以及含註解的起訖行。
    line: int
    first_line: int
    last_line: int
    text: str
    signature: str
    parameters: int = 0
    varargs: bool = False
    # 同一檔案裡直接呼叫的方法與建構子，以及用到的欄位。
    calls: set[int] = field(default_factory=set)
    fields: set[int] = field(default_factory=set)

    @property
    def is_type(self) -> bool:
        return self.kind in TYPES

    @property
    def label(self) -> str:
        return f"{','.join(self.names) or '初始化區塊'}@{self.line}"

    @property
    def block(self) -> str:
        """附全文時的寫法；切割時以同樣的寫法計算大小。"""
        return f"### {self.label}\n{self.text}\n\n"

    @property
    def reference(self) -> str:
        return f"- {self.label} `{self.signature}`\n"


@dataclass
class Part:
    # 這一份要處理的成員；每個成員只會出現在一份。
    targets: list[int]
    # 一起讀的成員，例如只有這幾個方法呼叫的私有方法；可以和其他份重複。
    context: list[int]
    # 要等哪幾份做完，才看得到它們的說明。
    after: list[int]


def walk(node: Node) -> Iterator[Node]:
    yield node
    for child in node.named_children:
        yield from walk(child)


def read_members(source: bytes) -> list[Member]:
    members: list[Member] = []
    nodes: list[Node] = []

    def text(start: int, end: int) -> str:
        return source[start:end].decode("utf-8", "replace")

    # 不讀 start_point.row，原因見 apply_javadocs.py 的 declaration_line。
    def line(offset: int) -> int:
        return source.count(b"\n", 0, offset) + 1

    def add(node: Node, owner: int | None) -> int:
        body = node.child_by_field_name("body")
        first = node
        # 緊接在前面的註解屬於這個成員。
        while (
            (previous := first.prev_named_sibling) is not None
            and previous.type in ("block_comment", "line_comment")
            and b"\n" in source[source.rfind(b"\n", 0, previous.start_byte) : previous.start_byte + 1]
            and not source[source.rfind(b"\n", 0, previous.start_byte) + 1 : previous.start_byte].strip()
        ):
            first = previous
        end = body.start_byte if body is not None and node.type in TYPES else node.end_byte
        parameters = node.child_by_field_name("parameters")
        name = node.child_by_field_name("name")
        names = [name] if name is not None else [
            item.child_by_field_name("name")
            for item in node.named_children
            if item.type == "variable_declarator"
        ]
        arguments = [] if parameters is None else [
            item
            for item in parameters.named_children
            if item.type in ("formal_parameter", "spread_parameter")
        ]
        named = next((item for item in names if item), node)
        nodes.append(node)
        members.append(
            Member(
                kind=node.type,
                names=tuple(text(item.start_byte, item.end_byte) for item in names if item),
                owner=owner,
                start=node.start_byte,
                line=line(named.start_byte),
                first_line=line(first.start_byte),
                last_line=line(end),
                text=text(first.start_byte, end).strip(),
                signature=" ".join(
                    text(node.start_byte, body.start_byte if body is not None else node.end_byte)
                    .split()
                ),
                parameters=len(arguments),
                varargs=any(item.type == "spread_parameter" for item in arguments),
            )
        )
        return len(members) - 1

    def visit(node: Node, owner: int | None) -> None:
        for child in node.named_children:
            if child.type in TYPES:
                index = add(child, owner)
                body = child.child_by_field_name("body")
                if body is not None:
                    visit(body, index)
            elif owner is not None and child.type in MEMBERS:
                add(child, owner)
            elif child.type == "enum_body_declarations":
                visit(child, owner)

    visit(Parser(LANGUAGE).parse(source).root_node, None)
    link(members, nodes, source)
    return members


def link(members: list[Member], nodes: list[Node], source: bytes) -> None:
    methods: dict[str, list[int]] = {}
    fields: dict[str, list[int]] = {}
    for index, member in enumerate(members):
        if member.kind == "method_declaration" or member.kind in CONSTRUCTORS:
            for name in member.names:
                methods.setdefault(name, []).append(index)
        elif member.kind in FIELDS:
            for name in member.names:
                fields.setdefault(name, []).append(index)

    def name_of(node: Node | None) -> str:
        return "" if node is None else source[node.start_byte : node.end_byte].decode("utf-8", "replace")

    def called(name: str, arguments: Node | None) -> Iterable[int]:
        found = methods.get(name, [])
        if arguments is None:
            return found
        count = len([item for item in arguments.named_children if "comment" not in item.type])
        return [
            index
            for index in found
            if members[index].kind == "compact_constructor_declaration"
            or members[index].parameters == count
            or (members[index].varargs and count >= members[index].parameters - 1)
        ]

    types = {name for member in members if member.is_type for name in member.names}
    for index, (member, node) in enumerate(zip(members, nodes, strict=True)):
        if member.is_type:
            continue
        for item in walk(node):
            if item.type == "method_invocation":
                target = item.child_by_field_name("object")
                # 其他物件的同名方法不算，例如 repository.save()。
                if target is None or name_of(target) in types | {"this"}:
                    name = name_of(item.child_by_field_name("name"))
                    member.calls.update(called(name, item.child_by_field_name("arguments")))
            elif item.type == "method_reference" and item.named_children:
                if name_of(item.named_children[0]) in types | {"this"}:
                    member.calls.update(called(name_of(item.named_children[-1]), None))
            elif item.type == "object_creation_expression":
                name = name_of(item.child_by_field_name("type")).split("<")[0].split(".")[-1]
                member.calls.update(called(name, item.child_by_field_name("arguments")))
            elif item.type == "explicit_constructor_invocation":
                if name_of(item.child_by_field_name("constructor")) == "this" and member.names:
                    member.calls.update(called(member.names[0], item.child_by_field_name("arguments")))
            elif item.type == "identifier":
                member.fields.update(fields.get(name_of(item), []))
        member.calls.discard(index)
        member.fields.discard(index)


def helpers(members: list[Member], targets: Iterable[int], wanted: set[int]) -> list[int]:
    """這幾個成員會用到、但不在處理範圍的成員；由近到遠，沿著呼叫一路找下去。"""
    found: list[int] = []
    queue = list(targets)
    seen = set(queue)
    for index in queue:
        for other in sorted(members[index].calls) + sorted(members[index].fields):
            if other not in seen and other not in wanted:
                seen.add(other)
                queue.append(other)
                found.append(other)
    return found


def neighbors(members: list[Member], part: Iterable[int], wanted: set[int]) -> list[int]:
    """直接或透過私有方法呼叫到、由其他份負責的成員。"""
    targets = set(part)
    reached = [*targets, *helpers(members, targets, wanted)]
    return sorted({call for index in reached for call in members[index].calls & wanted} - targets)


def group(members: list[Member], wanted: set[int], limit: int) -> list[list[int]]:
    """從關係最近的開始合併，只要合併後仍放得下。"""
    targets = sorted(index for index in wanted if not members[index].is_type)
    parent = {index: index for index in targets}
    content = {index: [index] for index in targets}

    def find(index: int) -> int:
        while parent[index] != index:
            index = parent[index]
        return index

    sizes = [size(member.block) for member in members]
    references = [size(member.reference) for member in members]

    def fits(indexes: list[int]) -> bool:
        used = [*indexes, *helpers(members, indexes, wanted)]
        total = sum(sizes[index] for index in used)
        total += sum(references[index] for index in neighbors(members, indexes, wanted))
        return total <= limit

    # 順序：多載、呼叫、共用欄位，用的人越少越相關。
    edges: list[tuple[int, int, int, int]] = []
    overloads: dict[tuple[int | None, str], int] = {}
    users: dict[int, list[int]] = {}
    for index in targets:
        member = members[index]
        if member.kind not in FIELDS:
            for name in member.names:
                if (member.owner, name) in overloads:
                    edges.append((0, 0, overloads[member.owner, name], index))
                overloads[member.owner, name] = index
        used = [index, *helpers(members, [index], wanted)]
        for call in {call for item in used for call in members[item].calls} & set(targets) - {index}:
            edges.append((1, 0, index, call))
        for item in {item for one in used for item in members[one].fields}:
            users.setdefault(item, []).append(index)
    for item, using in users.items():
        linked = [item, *using] if item in parent else using
        edges.extend((2, len(using), one, two) for one, two in pairwise(linked))
    for _, _, one, two in sorted(edges):
        first, second = find(one), find(two)
        if first != second and fits(content[first] + content[second]):
            parent[second] = first
            content[first] += content.pop(second)
    # 剩下的沒有關係或放不進同一份，只是湊在一起，減少子代理的數量。
    packed: list[list[int]] = []
    for items in sorted(content.values(), key=min):
        room = next((other for other in packed if fits(other + items)), None)
        if room is None:
            packed.append(items)
        else:
            room += items
    return sorted(sorted(items) for items in packed)


def split(members: list[Member], wanted: set[int], limit: int = MAX_CHARACTERS) -> list[Part]:
    """把 wanted 分成幾份；型別本身放在最後一份，等成員都有說明後才寫。"""
    groups = group(members, wanted, limit)
    owner = {index: number for number, items in enumerate(groups) for index in items}
    parts = [
        Part(
            targets=items,
            context=sorted(helpers(members, items, wanted)),
            after=sorted(
                {owner[index] for index in neighbors(members, items, wanted) if index in owner}
                - {number}
            ),
        )
        for number, items in enumerate(groups)
    ]
    types = sorted(index for index in wanted if members[index].is_type)
    if types:
        parts.append(Part(types, [], list(range(len(parts)))))
    return parts


def ready(parts: list[Part], done: set[int]) -> list[int]:
    """可以開始的份；互相等待時，先放行還缺最少的那一份。只能在沒有進行中的份時呼叫。"""
    waiting = {
        number: len(set(part.after) - done)
        for number, part in enumerate(parts)
        if number not in done
    }
    free = [number for number, count in waiting.items() if count == 0]
    if free or not waiting:
        return free
    return [min(waiting, key=lambda number: (waiting[number], number))]
