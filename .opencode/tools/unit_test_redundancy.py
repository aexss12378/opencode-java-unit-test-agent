"""找出多餘的測試，並從測試檔移除。

一個測試要同時符合兩點才算多餘，而且都要由「同一個」留下的測試補上：
- 它抓得到的錯誤（故意改壞程式），留下的測試全部抓得到。
- 它呼叫受測類別時傳入的內容、物件狀態與得到的結果，留下的測試也全部出現過。
  只看第一點不夠：PIT 不會「多加一個條件」，只有輸入相同才能確定這類錯誤也抓得到。

看不出來的一律留下：沒有直接呼叫受測方法、同名的測試方法、繼承來的測試。
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import NamedTuple

import tree_sitter_java
from tree_sitter import Language, Node, Parser

from unit_test_mutation import Mutation, used_by_static_initializer

LANGUAGE = Language(tree_sitter_java.language())
COMMENTS = ("line_comment", "block_comment")
MISSED = ("SURVIVED", "NO_COVERAGE")
# JUnit Platform 的編號，例如 [class:a.FooTest]/[nested-class:Late]/[test-template:rejects(int)]/[…]。
PLATFORM_METHOD = re.compile(r"\[(?:method|test-template|test-factory):([\w$]+)\(")
VINTAGE_METHOD = re.compile(r"\[test:([\w$]+)[(\[]")
JUNIT4_METHOD = re.compile(r"\.([\w$]+)(?:\[.*\])?\([\w$.]+\)$")


def method_name(unit: str) -> str:
    """PIT 的測試名稱換成 `#方法`，內部類別是 `$Inner#方法`；參數化的每一組都算同一個測試。"""
    nested = "".join(f"${name}" for name in re.findall(r"\[nested-class:([\w$]+)\]", unit))
    for pattern in (PLATFORM_METHOD, VINTAGE_METHOD, JUNIT4_METHOD):
        if match := pattern.search(unit):
            return f"{nested}#{match[1]}"
    return unit


def mutation_id(mutation: Mutation) -> str:
    return " ".join([mutation.owner, mutation.method, str(mutation.line), *mutation.key])


@dataclass(frozen=True)
class Evidence:
    """每個測試抓到哪些改法，以及呼叫受測方法時的輸入與結果。"""

    killed: dict[str, set[str]]
    # 每個被抓到的改法由哪些測試抓到；逾時之類分不出來的，算到執行過它的每個測試。
    killers: dict[str, set[str]]
    inputs: dict[str, set[str]]


def killers(mutations: list[Mutation]) -> dict[str, set[str]]:
    return {
        mutation_id(item): set(map(method_name, item.killing or item.covering))
        for item in mutations
        if item.status not in MISSED
    }


def collect(mutations: list[Mutation], inputs: list[list[str]]) -> Evidence:
    found = killers(mutations)
    # 靜態初始化只在第一個測試執行，PIT 因此只算到那個測試，不能用來比較；刪除後再用全部測試重驗。
    static = used_by_static_initializer(mutations)
    killed: dict[str, set[str]] = {}
    for item in mutations:
        if (item.owner, item.method) not in static:
            for test in found.get(mutation_id(item), ()):
                killed.setdefault(test, set()).add(mutation_id(item))
    called: dict[str, set[str]] = {}
    for method, test, content in inputs:
        called.setdefault(test, set()).add(f"{method} {content}")
    return Evidence(killed, found, called)


def redundant(tests: list[str], keepers: set[str], evidence: Evidence) -> dict[str, str]:
    """回傳多餘的測試，以及能取代它的測試。`tests` 依檔案順序；兩個互相能取代時留下前面的。"""

    def covers(kept: str, test: str) -> bool:
        return (
            evidence.killed.get(test, set()) <= evidence.killed.get(kept, set())
            and evidence.inputs[test] <= evidence.inputs.get(kept, set())
        )

    remaining = [test for test in tests if test in keepers]
    removed = []
    for test in reversed(tests):
        if evidence.inputs.get(test) and any(
            covers(kept, test) for kept in remaining if kept != test
        ):
            removed.append(test)
            if test in remaining:
                remaining.remove(test)
    # 選最接近的：呼叫最少的那個，最可能在驗證同一條規則。
    return {
        test: min(
            (kept for kept in remaining if covers(kept, test)),
            key=lambda kept: (len(evidence.inputs[kept]), remaining.index(kept)),
        )
        for test in reversed(removed)
    }


def culprits(before: dict[str, set[str]], after: dict[str, set[str]], removed: set[str]) -> set[str]:
    """刪除後少抓了哪些改法，要把哪些測試放回去；找不到是誰就全部放回。"""
    found: set[str] = set()
    for lost in before.keys() - after.keys():
        found |= (before[lost] & removed) or removed
    return found


class TestMethod(NamedTuple):
    name: str
    start: int
    end: int
    code: str


def declared(node: Node, prefix: str = "") -> Iterator[tuple[str, Node]]:
    """每個方法與它的名稱；最外層類別不寫，內部類別寫成 `$Inner#方法`。"""
    for child in node.named_children:
        if child.type == "method_declaration":
            name = child.child_by_field_name("name")
            if name is not None and name.text is not None:
                yield f"{prefix}#{name.text.decode()}", child
        elif child.type == "class_declaration":
            name = child.child_by_field_name("name")
            body = child.child_by_field_name("body")
            if name is not None and name.text is not None and body is not None:
                outer = node.type == "program"
                yield from declared(body, prefix if outer else f"{prefix}${name.text.decode()}")


def modifiers(method: Node) -> list[str]:
    return [item.type for part in method.children if part.type == "modifiers" for item in part.children]


def start_with_comments(content: bytes, method: Node) -> int:
    """方法上方緊接的註解一起刪；和前一個成員寫在同一行的註解不算。"""
    start = method.start_byte
    previous = method.prev_named_sibling
    while previous is not None and previous.type in COMMENTS:
        line = content[content.rfind(b"\n", 0, previous.start_byte) + 1 : previous.start_byte]
        if line.strip() or content[previous.end_byte : start].count(b"\n") > 1:
            break
        start, previous = previous.start_byte, previous.prev_named_sibling
    return start


def candidate_methods(content: bytes) -> list[TestMethod]:
    """依檔案順序列出名稱不重複、有註記的方法；同名的方法分不出是哪一個，不列。"""
    found: dict[str, list[TestMethod]] = {}
    for name, node in declared(Parser(LANGUAGE).parse(content).root_node):
        kinds = modifiers(node)
        if "static" in kinds or not {"annotation", "marker_annotation"} & set(kinds):
            continue
        start = start_with_comments(content, node)
        code = content[start : node.end_byte].decode()
        found.setdefault(name, []).append(TestMethod(name, start, node.end_byte, code))
    return sorted((items[0] for items in found.values() if len(items) == 1), key=lambda item: item.start)


def cut(content: bytes, start: int, end: int) -> bytes:
    """刪掉整段，連同前面的縮排、空行和後面的換行。"""
    before = content[:start].rstrip(b" \t")
    after = re.sub(rb"\A[ \t]*\r?\n", b"", content[end:])
    if re.search(rb"\n[ \t]*\r?\n\Z", before):
        before = re.sub(rb"[ \t]*\r?\n\Z", b"", before)
    elif re.search(rb"\{[ \t]*\r?\n\Z", before):
        after = re.sub(rb"\A[ \t]*\r?\n", b"", after)
    return before + after


def occurrences(content: bytes, name: str) -> int:
    text = re.sub(rb"(?m)^\s*import\s[^;]*;", b"", content)
    return len(re.findall(rb"(?<![\w$])" + re.escape(name.encode()) + rb"(?![\w$])", text))


def leftover(original: bytes, content: bytes, shared: set[str]) -> tuple[int, int] | None:
    """刪除測試後才變成沒人用的 import、私有方法或參數來源；`shared` 是其他測試檔也提到的名稱。"""
    root = Parser(LANGUAGE).parse(content).root_node
    for node in root.named_children:
        if node.type == "import_declaration" and node.text is not None:
            name = node.text.decode().rstrip("; \t").rpartition(".")[2]
            if name != "*" and occurrences(original, name) > 0 == occurrences(content, name):
                return node.start_byte, node.end_byte
    for full_name, node in declared(root):
        name = full_name.partition("#")[2]
        kinds = modifiers(node)
        if (
            ("private" in kinds or ("static" in kinds and name not in shared))
            and not {"annotation", "marker_annotation"} & set(kinds)
            and occurrences(original, name) > 1 == occurrences(content, name)
        ):
            return start_with_comments(content, node), node.end_byte
    return None


def remove_tests(original: bytes, names: set[str], shared: set[str]) -> bytes:
    content = original
    for method in reversed(candidate_methods(original)):
        if method.name in names:
            content = cut(content, method.start, method.end)
    while names and (span := leftover(original, content, shared)) is not None:
        content = cut(content, *span)
    return content
