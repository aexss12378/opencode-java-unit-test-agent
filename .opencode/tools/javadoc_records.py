"""Javadoc 工具之間交換的資料格式。

準備、驗證與發布工具各自讀寫同一份狀態檔。寫在這裡，欄位改名或刪除時，
型別檢查會指出所有還在使用舊欄位的地方，不必等到推送之後才出錯。
"""

from __future__ import annotations

from typing import Literal, NotRequired, TypedDict


class FailedFile(TypedDict):
    path: str
    reason: str


class BlockedDeclaration(TypedDict):
    path: str
    line: int
    name: str
    reason: str


class CommandRun(TypedDict):
    name: str
    command: str
    output: str


class Validation(TypedDict):
    changed_files: list[str]
    failed_files: list[FailedFile]
    blocked_declarations: list[BlockedDeclaration]
    commands: list[CommandRun]
    java_note: NotRequired[str]


class Publication(TypedDict):
    status: Literal["no-changes", "published"]
    url: NotRequired[str]
    commit_sha: NotRequired[str]
    publisher: NotRequired[str]


class State(TypedDict):
    version: int
    run_id: str
    worktree: str
    branch: str
    default_branch: str
    base_sha: str
    status: Literal["prepared", "validated", "published"]
    files: list[str]
    validation: Validation | None
    publication: NotRequired[Publication]
