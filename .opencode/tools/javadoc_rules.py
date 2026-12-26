"""把工程師確認過的規則（OpenSpec 情境）連到對應方法的 Javadoc。

連結由工具依情境最後一行記錄的程式位置產生，不經過代理，所以不會連到不存在的規則。
"""

from __future__ import annotations

import html
import re
from pathlib import Path
from typing import NamedTuple

from apply_javadocs import replace_javadocs
from javadoc_declarations import Declaration, scan
from unit_test_brief import CONFIRMED_CODE, SCENARIO, SPEC_ROOT

# Javadoc 標準的文字參照寫法，用在沒有網址的文件。
LINK = re.compile(rf'^@see\s+"{re.escape(SPEC_ROOT)}.*"\s*$')


class ConfirmedRule(NamedTuple):
    method: str
    # 規格檔與行號，例如 openspec/specs/loan/spec.md:9-14。
    location: str
    link: str


def confirmed_rules(worktree: Path, path: str) -> list[ConfirmedRule]:
    """列出這個 Java 檔案的情境，依規格檔裡的順序。"""
    found = []
    for file in sorted((worktree / SPEC_ROOT).rglob("spec.md")):
        name = file.relative_to(worktree).as_posix()
        start, title = 0, ""
        lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
        for number, line in enumerate(lines, start=1):
            if line.startswith("#"):
                start, title = number, line.removeprefix(SCENARIO) if line.startswith(SCENARIO) else ""
            match = CONFIRMED_CODE.fullmatch(line.strip())
            if match and match[1] == path and title:
                # 雙引號會提早結束參照；其餘字元要能放進 HTML 與註解。
                text = html.escape(title.strip().replace('"', "'"), quote=False)
                text = text.replace("*/", "*&#47;").replace("@", "&#64;").replace("\\", "&#92;")
                found.append(
                    ConfirmedRule(match[2], f"{name}:{start}-{number}", f'@see "{name}：{text}"')
                )
    return found


def javadoc_body(source: bytes, item: Declaration) -> str:
    raw = source[item.javadoc_start : item.javadoc_end].decode()
    lines = raw.removeprefix("/**").removesuffix("*/").splitlines()
    return "\n".join(re.sub(r"^\s*\* ?", "", line).rstrip() for line in lines).strip()


def link_rules(source: bytes, path: str, rules: list[ConfirmedRule], codec: str) -> bytes:
    """更新連結：補上缺的，移除規格裡已經沒有的。沒有 Javadoc 的宣告不處理。

    規格只記方法名稱，所以同名的多載都會連到。
    """
    changes = []
    for item in scan(source, path):
        if not item.has_javadoc:
            continue
        body = javadoc_body(source, item)
        kept = [line for line in body.split("\n") if not LINK.match(line)]
        links = [
            # 專案的編碼沒有的字改用 HTML 實體。
            rule.link.encode(codec, "xmlcharrefreplace").decode(codec)
            for rule in rules
            if item.visible and item.kind == "method_declaration" and rule.method == item.name
        ]
        if links == [line.strip() for line in body.split("\n") if LINK.match(line)]:
            continue
        text = "\n".join(kept).rstrip()
        if links and text and not re.search(r"^@\w", text, re.M):
            text += "\n"
        updated = "\n".join([text, *links] if text else links)
        if updated:
            changes.append((item, updated))
    return replace_javadocs(source, changes) if changes else source
