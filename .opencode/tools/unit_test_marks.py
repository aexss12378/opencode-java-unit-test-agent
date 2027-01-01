"""在測試方法上方用註解標明預期結果是依規格，還是照當時的程式推測。

由發布工具在合併提交時加上，不靠子代理記得寫。用註解而不用 `@Tag`：JUnit 4 也適用、不必多匯入，
而且測試失敗時打開那個方法就看得到完整說明。規格寫明的測試不標。
開頭固定是「推測：」（英文 `Inferred:`），一次搜尋就能全部找到。
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import NamedTuple

import tree_sitter_java
from tree_sitter import Language, Node, Parser

from unit_test_records import PassedSubmission, UnrelatedFieldTests
from unit_test_unrelated import remove_block, block_text
from validate_unit_test import RequestError

LANGUAGE = Language(tree_sitter_java.language())


class Marks(NamedTuple):
    inferred: str
    mixed: str
    suspect: str


CHINESE = Marks(
    "// 推測：規格沒寫，預期結果照寫測試當時的程式。失敗代表行為變了，請確認是改壞還是刻意修改。",
    "// 推測：部分預期結果規格沒寫，照寫測試當時的程式；其餘照規格。失敗時先核對規格，再判斷是違反規格還是行為變了。",
    "// 推測：預期結果照寫測試當時的程式，但那段程式可能有錯，理由在加入這個測試的 PR。失敗可能代表錯誤已經修好。",
)
# 專案不是用 UTF-8 編譯時，測試檔只能有 ASCII 字元。
ENGLISH = Marks(
    "// Inferred: not in the spec; expected results follow the code when this test was written. "
    "A failure means behavior changed; check whether that was intended.",
    "// Inferred: partly from the code when this test was written, partly from the spec. "
    "On failure, check the spec first to tell a violation from a behavior change.",
    "// Inferred: expected results follow the code when this test was written, but that code may be wrong; "
    "see the pull request that added this test. A failure may mean it was fixed.",
)
OLD_MARKS = re.compile(
    "^[ \t]*(?:{})[ \t]*\r?\n".format("|".join(map(re.escape, (*CHINESE, *ENGLISH)))).encode(),
    re.MULTILINE,
)


def methods(node: Node) -> Iterator[Node]:
    for child in node.named_children:
        if child.type == "method_declaration":
            yield child
        yield from methods(child)


def modifiers(method: Node) -> list[str]:
    return [item.type for part in method.children if part.type == "modifiers" for item in part.children]


def find_tests(content: bytes) -> dict[str, list[int]]:
    """每個方法名稱的宣告從哪裡開始；同名的參數來源（`@MethodSource`）和輔助方法不算。"""
    found: dict[str, list[tuple[bool, int]]] = {}
    for method in methods(Parser(LANGUAGE).parse(content).root_node):
        name = method.child_by_field_name("name")
        kinds = modifiers(method)
        if name is None or "static" in kinds:
            continue
        annotated = bool({"annotation", "marker_annotation"} & set(kinds))
        text = content[name.start_byte : name.end_byte].decode()
        found.setdefault(text, []).append((annotated, method.start_byte))
    return {
        name: [start for annotated, start in items if annotated] or [start for _, start in items]
        for name, items in found.items()
    }


def class_end(content: bytes, class_name: str) -> int | None:
    """最外層類別右大括號的位置。"""
    for node in Parser(LANGUAGE).parse(content).root_node.named_children:
        body = node.child_by_field_name("body")
        name = node.child_by_field_name("name")
        if body is not None and name is not None and name.text == class_name.encode():
            return body.end_byte - 1
    return None


def insert(
    content: bytes, test_class: str, generated: UnrelatedFieldTests, *, ascii_only: bool
) -> bytes:
    """把工具產生的測試放在測試類別的最後面，取代之前產生的那一段。"""
    text = content.decode("utf-8")
    newline = "\r\n" if "\r\n" in text else "\n"
    block = block_text(generated, ascii_only=ascii_only)
    encoded = remove_block(text.replace("\r\n", "\n")).encode()
    end = class_end(encoded, test_class)
    if end is None:
        raise RequestError("找不到測試類別的結尾")
    merged = encoded[:end].decode().rstrip(" ") + block + encoded[end:].decode()
    return merged.replace("\n", newline).encode()


def mark_tests(
    content: bytes, submission: PassedSubmission, suspects: set[str], *, ascii_only: bool
) -> tuple[bytes, list[str]]:
    """回傳加上標記的測試檔，以及找不到宣告而沒標到的測試方法。

    舊標記先全部拿掉：重做測試時，規格可能已經補上。
    """
    marks = ENGLISH if ascii_only else CHINESE
    content = OLD_MARKS.sub(b"", content)
    specified = {name for item in submission["rules"] for name in item["tests"]}
    inferred = {name for item in submission["assumptions"] for name in item["tests"]} | suspects
    tests = find_tests(content)
    places = {
        start: marks.suspect
        if name in suspects
        else marks.mixed
        if name in specified
        else marks.inferred
        for name in inferred
        for start in tests.get(name, [])
    }
    newline = b"\r\n" if b"\r\n" in content else b"\n"
    for start, mark in sorted(places.items(), reverse=True):
        before = content[content.rfind(b"\n", 0, start) + 1 : start]
        # 方法和前面的程式寫在同一行時，先換行，才不會把程式變成註解。
        indent, lead = (b"", newline) if before.strip() else (before, b"")
        content = content[:start] + lead + mark.encode() + newline + indent + content[start:]
    return content, sorted(inferred - set(tests))
