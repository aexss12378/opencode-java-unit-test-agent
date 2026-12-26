"""限制 /javadoc 兩個代理的檔案與工具範圍；其他代理只擋專用的工具。

子代理只能讀指定的工作樹：主專案目前的分支可能和工作樹的版本不同，讀錯會寫出不符的 Javadoc。
任何例外都以非零結束，由 settings.json 轉成拒絕。
"""

from __future__ import annotations

import re
from pathlib import Path, PurePath
from typing import Any

from agent_guard import relative_path, run, secret_file

WORKER = "javadoc-worker"
ORCHESTRATOR = "javadoc-orchestrator"
MCP_PREFIX = "mcp__javadoc__"
# 只有指定的代理能呼叫，其他代理與主對話一律拒絕。
RESTRICTED_TOOLS = {
    f"{MCP_PREFIX}prepare_javadocs": ORCHESTRATOR,
    f"{MCP_PREFIX}next_javadoc_files": ORCHESTRATOR,
    f"{MCP_PREFIX}validate_javadocs": ORCHESTRATOR,
    f"{MCP_PREFIX}publish_javadocs": ORCHESTRATOR,
    f"{MCP_PREFIX}apply_javadocs": WORKER,
    f"{MCP_PREFIX}submit_javadoc": WORKER,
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
    if tool in RESTRICTED_TOOLS:
        if agent == RESTRICTED_TOOLS[tool]:
            return "allow", ""
        return "deny", f"只有 {RESTRICTED_TOOLS[tool]} 代理可以使用 {tool}。"
    if agent not in (WORKER, ORCHESTRATOR):
        return None

    arguments = data["tool_input"]
    if agent == WORKER and tool in ("Read", "Glob", "Grep"):
        return decide_read(tool, arguments, root, Path(data["cwd"]))
    # 子代理 tools 欄位的 Agent(類型) 限制不生效，所以在這裡檢查。
    if (
        agent == ORCHESTRATOR
        and tool == "Agent"
        and arguments.get("subagent_type") == WORKER
    ):
        return "allow", ""
    return "deny", f"{agent} 不得使用 {tool}。"


if __name__ == "__main__":
    run(decide)
