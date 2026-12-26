# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "mcp==2.4.1",
#   "tree-sitter==0.26.1",
#   "tree-sitter-java==0.23.5",
# ]
# ///
"""把 Javadoc 的準備、派工紀錄、寫入、驗證與發布工具包成 MCP，供 Claude Code 使用。"""

from __future__ import annotations

import json
from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp_backend import run_backend
from pydantic import BaseModel, ConfigDict, Field

Worktree = Annotated[str, Field(pattern=r"^javadoc-worktrees/[0-9a-f-]{36}$")]
SourcePath = Annotated[
    str,
    Field(min_length=1, description="提示詞指定的 path，不含 worktree 前綴"),
]


PartNumber = Annotated[int, Field(ge=1, description="提示詞指定的 part")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Change(BaseModel):
    # 內文開頭的空白可能是縮排，所以不去除前後空白。
    model_config = ConfigDict(extra="forbid")

    line: int = Field(ge=1, description="宣告名稱目前所在的行號")
    name: str = Field(min_length=1, description="宣告名稱")
    javadoc: str = Field(
        min_length=1,
        max_length=50000,
        description="只填 Javadoc 內文，不含 /**、行首 * 或 */",
    )


class BlockedDeclaration(Input):
    line: int = Field(ge=1, description="宣告名稱目前所在的行號")
    name: str = Field(min_length=1)
    reason: str = Field(
        min_length=1, max_length=4000, description="規格與原始碼衝突的地方，附規格位置"
    )


server = MCPServer("javadoc")


@server.tool(structured_output=False)
async def prepare_javadocs(
    target_path: Annotated[
        str | None,
        Field(description="省略代表整個專案；否則是單一 Java 檔案的專案相對路徑"),
    ] = None,
) -> str:
    """從遠端預設分支建立 Javadoc 專用分支與工作樹，並找出要處理的正式 Java 檔案。"""
    payload = {} if target_path is None else {"target_path": target_path}
    result = json.loads(await run_backend("prepare_javadoc_workspace.py", payload))
    # 檔案由 next_javadoc_files 分批提供，不必一次列出整個專案。
    if "files" in result:
        result["file_count"] = len(result.pop("files"))
        result["skipped_count"] = len(result.pop("skipped_files"))
    return json.dumps(result, ensure_ascii=False)


@server.tool(structured_output=False)
async def next_javadoc_files(worktree: Worktree) -> str:
    """取得下一批子代理的提示詞；上一批子代理全部結束後才能再次呼叫。"""
    return await run_backend("next_javadoc_files.py", {"worktree": worktree})


@server.tool(structured_output=False)
async def apply_javadocs(
    worktree: Worktree,
    path: SourcePath,
    changes: Annotated[list[Change], Field(min_length=1, max_length=100)],
) -> str:
    """依目前行號與宣告名稱新增或整段取代一批 Javadoc；任一項不合法時整批不寫入。"""
    return await run_backend(
        "apply_javadocs.py",
        {
            "worktree": worktree,
            "path": path,
            "changes": [change.model_dump() for change in changes],
        },
    )


@server.tool(structured_output=False)
async def submit_javadoc(
    worktree: Worktree,
    path: SourcePath,
    status: Literal["completed", "failed"],
    message: Annotated[
        str, Field(max_length=4000, description="failed 時必填：無法完成的具體原因")
    ] = "",
    blocked_declarations: Annotated[
        list[BlockedDeclaration],
        Field(description="規格與原始碼衝突而沒有修改的宣告"),
    ] = [],  # noqa: B006 - 只會轉成 JSON，不會被改動
) -> str:
    """回報單一檔案的結果；completed 會當場檢查有沒有漏寫，回傳 incomplete 時要補完再回報。"""
    return await run_backend(
        "submit_javadoc.py",
        {
            "worktree": worktree,
            "path": path,
            "status": status,
            "message": message,
            "blocked_declarations": [item.model_dump() for item in blocked_declarations],
        },
    )


@server.tool(structured_output=False)
async def read_javadoc_part(worktree: Worktree, path: SourcePath, part: PartNumber) -> str:
    """大檔案專用：讀取這一份要處理的宣告全文、一起讀的成員，以及呼叫到的宣告的說明。"""
    result = await run_backend(
        "read_javadoc_part.py", {"worktree": worktree, "path": path, "part": part}
    )
    return str(json.loads(result).get("brief", result))


@server.tool(structured_output=False)
async def submit_javadoc_part(
    worktree: Worktree,
    path: SourcePath,
    part: PartNumber,
    changes: Annotated[
        list[Change], Field(max_length=100, description="要新增或整段取代的 Javadoc")
    ] = [],  # noqa: B006 - 只會轉成 JSON，不會被改動
    blocked_declarations: Annotated[
        list[BlockedDeclaration],
        Field(description="規格與原始碼衝突而沒有修改的宣告"),
    ] = [],  # noqa: B006
    failure: Annotated[
        str, Field(max_length=4000, description="只在確實無法完成時填寫：具體原因")
    ] = "",
) -> str:
    """大檔案專用：分批交回這一份的 Javadoc，由工具保存。

    已交的會保留；回傳 incomplete 時只補交列出的宣告，回傳 recorded 才算完成。
    """
    return await run_backend(
        "submit_javadoc_part.py",
        {
            "worktree": worktree,
            "path": path,
            "part": part,
            "changes": [change.model_dump() for change in changes],
            "blocked_declarations": [item.model_dump() for item in blocked_declarations],
            "failure": failure,
        },
    )


@server.tool(structured_output=False)
async def validate_javadocs(worktree: Worktree) -> str:
    """全部檔案都有結果後呼叫：還原未完成的檔案，確認只改了 Javadoc，再執行 Maven 編譯與 Javadoc 檢查。"""
    result = json.loads(await run_backend("validate_javadocs.py", {"worktree": worktree}))
    # Maven 的完整輸出留在執行紀錄，協調代理只需要知道跑了哪些指令。
    if "commands" in result:
        result["commands"] = [item["command"] for item in result["commands"]]
    return json.dumps(result, ensure_ascii=False)


@server.tool(structured_output=False)
async def publish_javadocs(worktree: Worktree) -> str:
    """把驗證通過的 Javadoc 變更存成單一提交、推送並建立 Draft PR；不會轉為 Ready 或合併。"""
    return await run_backend("publish_javadocs.py", {"worktree": worktree})


if __name__ == "__main__":
    server.run("stdio")
