"""各流程的 MCP 伺服器共用：以子行程執行後端工具，並回傳 JSON 文字。"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

TOOLS = Path(__file__).resolve().parent
# 後端收到 SIGTERM 後會先停掉 Maven 或 Git，再輸出結果；逾時才強制結束。
CANCEL_GRACE_SECONDS = 15


def project_root() -> Path:
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or TOOLS.parents[1]).resolve()


async def run_backend(script: str, payload: dict[str, Any], *arguments: str) -> str:
    root = project_root()
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(TOOLS / script),
        "--repo",
        str(root),
        *arguments,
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
