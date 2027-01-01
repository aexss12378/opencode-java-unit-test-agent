"""讀取這次改動新增的 OpenSpec 變更紀錄（proposal.md）。"""

from __future__ import annotations

import re
from pathlib import Path

from submit_unit_test import git

PROPOSAL = re.compile(r"openspec/changes/.+/proposal\.md")


def why(text: str) -> str:
    """取出變更紀錄的原因；註解不算內容。"""
    section = re.search(r"^## Why[ \t]*$(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    return re.sub(r"<!--.*?-->", "", section[1], flags=re.DOTALL).strip() if section else ""


def explained_records(repo: Path, head: str, changes: list[tuple[str, str]]) -> list[str]:
    """這次新增、而且寫了原因的變更紀錄；舊紀錄不能拿來抵用。"""
    texts = [
        git(repo, "show", f"{head}:{path}")
        for status, path in changes
        if status == "A" and PROPOSAL.fullmatch(path)
    ]
    return [text for text in texts if why(text)]
