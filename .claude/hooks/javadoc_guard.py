"""限制 javadoc-worker 子代理的檔案與工具範圍，並讓協調工具只能由主對話使用。

子代理只能讀指定的工作樹：主專案目前的分支可能和工作樹的版本不同，讀錯會寫出不符的 Javadoc。
任何例外都以非零結束，由 settings.json 轉成拒絕。

子代理的對話被壓縮後，原始碼只剩摘要。PreCompact 會記下這件事，之後要重新讀過才能寫入。
"""

from __future__ import annotations

import json
import re
import tempfile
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
    f"{MCP_PREFIX}read_javadoc_part",
    f"{MCP_PREFIX}submit_javadoc_part",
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


def reread_file(data: dict[str, Any]) -> Path:
    """壓縮後才存在；內容是壓縮後重新讀過哪些檔案或哪幾份。"""
    name = re.sub(r"[^\w-]", "", data["agent_id"])
    return Path(tempfile.gettempdir()) / f"opencode-javadoc-compacted-{name}.json"


def source_key(data: dict[str, Any], root: Path) -> str:
    arguments = data["tool_input"]
    if data["tool_name"] == "Read":
        return relative_path(root, Path(data["cwd"]), arguments["file_path"]) or ""
    part = f"#{arguments['part']}" if "part" in arguments else ""
    return f"{arguments.get('worktree')}/{arguments.get('path')}{part}"


def check_compaction(data: dict[str, Any], root: Path) -> tuple[str, str] | None:
    file = reread_file(data)
    if not file.is_file():
        return None
    read = json.loads(file.read_text(encoding="utf-8"))
    key = source_key(data, root)
    tool = data["tool_name"].removeprefix(MCP_PREFIX)
    if tool in ("Read", "read_javadoc_part"):
        file.write_text(json.dumps([*read, key]), encoding="utf-8")
    elif tool in ("apply_javadocs", "submit_javadoc_part") and key not in read:
        source = "目標檔案" if tool == "apply_javadocs" else "這一份（read_javadoc_part）"
        return "deny", f"對話剛被壓縮，原始碼只剩摘要。先重新讀取{source}，再依原始碼撰寫。"
    return None


def decide(data: dict[str, Any], root: Path) -> tuple[str, str] | None:
    agent = data.get("agent_type")
    if data.get("hook_event_name") == "PreCompact":
        if agent == WORKER:
            reread_file(data).write_text("[]", encoding="utf-8")
        return None
    tool = data["tool_name"]
    if tool in WORKER_TOOLS:
        if agent == WORKER:
            return check_compaction(data, root) or ("allow", "")
        return "deny", f"只有 {WORKER} 子代理可以使用 {tool}。"
    if tool in COORDINATION_TOOLS:
        # agent_id 只出現在子代理；主對話交給 /javadoc 的 allowed-tools 決定要不要詢問。
        if agent == WORKER or "agent_id" in data:
            return "deny", f"只有主對話可以使用 {tool}。"
        return None
    if agent != WORKER:
        return None
    if tool in ("Read", "Glob", "Grep"):
        decision = decide_read(tool, data["tool_input"], root, Path(data["cwd"]))
        if tool == "Read" and decision[0] == "allow":
            check_compaction(data, root)
        return decision
    return "deny", f"{WORKER} 不得使用 {tool}。"


if __name__ == "__main__":
    run(decide)
