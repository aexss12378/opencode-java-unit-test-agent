# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "mcp==2.4.1",
#   "tree-sitter==0.26.0",
#   "tree-sitter-java==0.23.5",
# ]
# ///
"""把單元測試的排序、準備、驗證與發布工具包成 MCP，供 OpenCode 以外的 harness 使用。"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Annotated, Any

from mcp.server import MCPServer
from pydantic import BaseModel, ConfigDict, Field

TOOLS = Path(__file__).resolve().parent
# 後端收到 SIGTERM 後會先停掉 Maven 或 Git，再輸出結果；逾時才強制結束。
CANCEL_GRACE_SECONDS = 15

TargetClass = Annotated[
    str, Field(pattern=r"^[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+$")
]
Worktree = Annotated[
    str, Field(pattern=r"^unit-test-worktrees/[a-z0-9][a-z0-9-]*$")
]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class WorkspaceTarget(Input):
    target_class: TargetClass


class TestCase(Input):
    id: str = Field(pattern=r"^UT-[0-9]{3,}$")
    scenario: str = Field(
        min_length=1, max_length=4000, description="測試情境、輸入與前置條件"
    )
    expected: str = Field(
        min_length=1, max_length=4000, description="可觀察的預期結果"
    )
    evidence: str = Field(
        min_length=1,
        max_length=4000,
        description="外部規格位置，或以「目前實作：」標示的行為依據",
    )


def project_root() -> Path:
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or TOOLS.parents[1]).resolve()


async def run_backend(script: str, payload: dict[str, Any]) -> str:
    root = project_root()
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(TOOLS / script),
        "--repo",
        str(root),
        cwd=root,
        env={
            **os.environ,
            "CI": "true",
            "TERM": "dumb",
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    communication = asyncio.ensure_future(
        process.communicate(json.dumps(payload).encode())
    )
    try:
        stdout, stderr = await asyncio.shield(communication)
    except asyncio.CancelledError:
        if process.returncode is None:
            process.terminate()
        # 等待期間框架可能再次取消，所以收尾放在獨立的 task。
        cleanup = asyncio.ensure_future(stop_backend(process, communication))
        _CLEANUPS.add(cleanup)
        cleanup.add_done_callback(_CLEANUPS.discard)
        raise
    try:
        return json.dumps(json.loads(stdout), ensure_ascii=False)
    except ValueError:
        return json.dumps(
            {
                "status": "tool-error",
                "message": f"{script} 沒有回傳有效 JSON",
                "exit_code": process.returncode,
                "stderr": stderr.decode("utf-8", "replace").strip()[-4000:],
            },
            ensure_ascii=False,
        )


_CLEANUPS: set[asyncio.Future[None]] = set()


async def stop_backend(
    process: asyncio.subprocess.Process, communication: asyncio.Future[Any]
) -> None:
    try:
        await asyncio.wait_for(communication, CANCEL_GRACE_SECONDS)
    except asyncio.TimeoutError:
        if process.returncode is None:
            process.kill()


server = MCPServer("unit-test")


@server.tool(structured_output=False)
async def rank_unit_test_targets(
    scope: Annotated[
        list[Annotated[str, Field(min_length=1)]] | None,
        Field(
            max_length=50,
            description="只處理這些類別或套件；可用簡單名稱或完整名稱。省略代表整個專案",
        ),
    ] = None,
    changed_since: Annotated[
        str | None,
        Field(description="只處理從這個 Git 分支、標籤或提交之後改過的類別"),
    ] = None,
    limit: Annotated[
        int | None,
        Field(ge=1, le=50, description="最多處理幾個，預設 5；直接指定的類別不受限制"),
    ] = None,
) -> str:
    """掃描正式 Java 型別，依判斷、拒絕、計算等程式內容排出最值得先測的型別，並列出略過的數量與理由；不呼叫模型、不修改專案。"""
    return await run_backend(
        "rank_unit_test_targets.py",
        {"scope": scope, "changed_since": changed_since, "limit": limit},
    )


@server.tool(structured_output=False)
async def prepare_unit_test_workspaces(
    targets: Annotated[list[WorkspaceTarget], Field(max_length=50)],
) -> str:
    """為每個目標建立專案內可見的 detached Git worktree；不建立分支、不驗證或發布測試。"""
    return await run_backend(
        "prepare_unit_test_workspaces.py",
        {"targets": [target.model_dump() for target in targets]},
    )


@server.tool(structured_output=False)
async def read_unit_test_context(
    target_class: TargetClass,
    worktree: Worktree,
    omitted: Annotated[
        str,
        Field(
            max_length=500,
            description="選填。要補讀的內容：`類別全名#方法名稱` 或 `類別全名`",
        ),
    ] = "",
) -> str:
    """讀取受測類別全文，以及相依類別中寫測試會用到的部分；加上 omitted 可補讀被省略的內容。"""
    result = await run_backend(
        "read_unit_test_context.py",
        {"target_class": target_class, "worktree": worktree, "omitted": omitted},
    )
    return json.loads(result).get("context", result)


@server.tool(structured_output=False)
async def validate_unit_test(
    target_class: TargetClass,
    worktree: Worktree,
    test_cases: Annotated[list[TestCase], Field(min_length=1, max_length=50)],
) -> str:
    """在 prepare 建立的 detached worktree 中驗證單一 Java 型別測試檔，核對 Maven、Surefire 與 JaCoCo。"""
    return await run_backend(
        "validate_unit_test.py",
        {
            "target_class": target_class,
            "worktree": worktree,
            "test_cases": [case.model_dump() for case in test_cases],
        },
    )


@server.tool(structured_output=False)
async def publish_unit_test(target_class: TargetClass, worktree: Worktree) -> str:
    """將 validate_unit_test 通過的候選測試建立分支、提交、推送並建立 Draft PR；不會轉為 Ready、合併或清理 worktree。"""
    return await run_backend(
        "publish_unit_test.py",
        {"target_class": target_class, "worktree": worktree},
    )


if __name__ == "__main__":
    server.run("stdio")
