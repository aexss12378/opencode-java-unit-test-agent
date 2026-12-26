"""限制 javadoc-worker 子代理的檔案與工具範圍，並讓協調工具只能由主對話使用。

子代理只能讀指定的工作樹：主專案目前的分支可能和工作樹的版本不同，讀錯會寫出不符的 Javadoc。
任何例外都以非零結束，由 settings.json 轉成拒絕。
"""

from __future__ import annotations

import re
from pathlib import Path, PurePath
from typing import Any

from agent_guard import relative_path, run, secret_file

WORKER = "javadoc-worker"
MCP_PREFIX = "mcp__javadoc__"
# 協調由主對話負責，只派一層子代理；子代理都不能使用。
COORDINATION_TOOLS = {
    f"{MCP_PREFIX}prepare_javadocs",
    f"{MCP_PREFIX}next_javadoc_files",
    f"{MCP_PREFIX}validate_javadocs",
    f"{MCP_PREFIX}publish_javadocs",
}
WORKER_TOOLS = {
    f"{MCP_PREFIX}apply_javadocs",
    f"{MCP_PREFIX}submit_javadoc",
}
WORKTREE_PATH = re.compile(r"javadoc-worktrees/[0-9a-f-]{36}(?:/.+)?")


def decide_read(
    tool: str, arguments: dict[str, Any], root: Path, cwd: Path
) -> tuple[str, str]:
    value = arguments["file_path"] if tool == "Read" else arguments.get("path") or "."
    path = relative_path(root, cwd, value)
    if not path or not WORKTREE_PATH.fullmatch(path):
        return "deny", "只能讀取與搜尋提示詞指定的 worktree，路徑要以它開頭。"
    if secret_file(PurePath(path).name):
        return "deny", "不得讀取 .env。"
    pattern = PurePath(arguments.get("pattern", "") if tool == "Glob" else "")
    if pattern.is_absolute() or ".." in pattern.parts:
        return "deny", "pattern 不得使用絕對路徑或 `..`。"
    return "allow", ""


def decide(data: dict[str, Any], root: Path) -> tuple[str, str] | None:
    tool = data["tool_name"]
    agent = data.get("agent_type")
    if tool in WORKER_TOOLS:
        if agent == WORKER:
            return "allow", ""
        return "deny", f"只有 {WORKER} 子代理可以使用 {tool}。"
    if tool in COORDINATION_TOOLS:
        # agent_id 只出現在子代理；主對話交給 /javadoc 的 allowed-tools 決定要不要詢問。
        if agent == WORKER or "agent_id" in data:
            return "deny", f"只有主對話可以使用 {tool}。"
        return None
    if agent != WORKER:
        return None
    if tool in ("Read", "Glob", "Grep"):
        return decide_read(tool, data["tool_input"], root, Path(data["cwd"]))
    return "deny", f"{WORKER} 不得使用 {tool}。"


if __name__ == "__main__":
    run(decide)
