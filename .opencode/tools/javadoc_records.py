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


class Build(TypedDict):
    """一個要從同一個目錄編譯的 Maven 專案；modules 相對於 directory。"""

    directory: str
    modules: list[str]
    java_home: str
    java_note: str
    javadoc: bool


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


class StyleTool(TypedDict):
    version: str
    classpath: str
    java_home: str


class StyleViolation(TypedDict):
    line: int
    message: str
    check: str


class ReportedConflict(TypedDict):
    line: int
    name: str
    reason: str


class Outcome(TypedDict):
    """單一檔案的結果；每個檔案各存一份，子代理同時回報時才不會互相覆蓋。"""

    path: str
    status: Literal["completed", "failed"]
    message: str
    blocked_declarations: list[ReportedConflict]
    # 大檔案有幾份沒完成時，那幾份的宣告保持原樣，其餘照常更新。
    unfinished_declarations: NotRequired[list[ReportedConflict]]


class PartResult(TypedDict):
    """大檔案其中一份的進度；行號都是原始檔案的行號，不會因為別份寫入而改變。"""

    status: Literal["draft", "completed", "failed"]
    message: str
    # 以宣告在檔案中的順序為鍵。
    javadocs: dict[str, str]
    blocked: dict[str, str]


class State(TypedDict):
    version: int
    run_id: str
    worktree: str
    branch: str
    default_branch: str
    base_sha: str
    status: Literal["prepared", "validated", "published"]
    files: list[str]
    builds: list[Build]
    # 派工前就知道不能處理的檔案。
    skipped_files: list[FailedFile]
    validation: Validation | None
    style_tool: StyleTool
    dispatches: NotRequired[dict[str, int]]
    publication: NotRequired[Publication]
