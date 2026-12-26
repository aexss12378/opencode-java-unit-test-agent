"""限制 unit-test 與提問用子代理的檔案與工具範圍，並讓協調工具只能由主對話使用。

子代理 frontmatter 的 permissionMode 會被主對話的 acceptEdits、auto 等模式蓋過，
所以路徑限制必須放在這裡。任何例外都以非零結束，由 settings.json 轉成拒絕。
"""

from __future__ import annotations

import re
from pathlib import Path, PurePath
from typing import Any

from agent_guard import relative_path, run, secret_file

WORKER = "unit-test"
MCP_PREFIX = "mcp__unit-test__"
# 協調由主對話負責，只派一層子代理；子代理都不能使用。
COORDINATION_TOOLS = {
    f"{MCP_PREFIX}rank_unit_test_targets",
    f"{MCP_PREFIX}plan_unit_tests",
    f"{MCP_PREFIX}read_unit_test_specs",
    f"{MCP_PREFIX}prepare_unit_test_workspaces",
    f"{MCP_PREFIX}review_unit_test_survivors",
    f"{MCP_PREFIX}publish_unit_test",
}
WORKER_TOOLS = {
    f"{MCP_PREFIX}read_unit_test_brief",
    f"{MCP_PREFIX}read_unit_test_context",
    f"{MCP_PREFIX}validate_unit_test",
    f"{MCP_PREFIX}submit_unit_test",
}
# 只能讀檔與提問；檔案由工具依工程師的回答寫入。
ASKING_TOOLS = {
    f"{MCP_PREFIX}ask_spec_question": "unit-test-spec",
    f"{MCP_PREFIX}find_rule_changes": "unit-test-why",
    f"{MCP_PREFIX}record_rule_change": "unit-test-why",
}
SOURCE_PATH = re.compile(r"(?:.+/)?src/main/java/.+")
TEST_PATH = re.compile(r"unit-test-worktrees/[^/]+/(?:(?!src/)[^/]+/)*src/test/.+")


def decide_read(
    tool: str, arguments: dict[str, Any], root: Path, cwd: Path
) -> tuple[str, str]:
    if tool == "Read":
        path = relative_path(root, cwd, arguments["file_path"])
        if path and not secret_file(PurePath(path).name):
            return "allow", ""
        return "deny", "只能讀取專案內的檔案，且不得讀取 .env。"
    pattern = PurePath(arguments.get("pattern", "") if tool == "Glob" else "")
    inside = relative_path(root, cwd, arguments.get("path") or ".") is not None
    if inside and not pattern.is_absolute() and ".." not in pattern.parts:
        return "allow", ""
    return "deny", "只能搜尋專案內的檔案。"


def decide(data: dict[str, Any], root: Path) -> tuple[str, str] | None:
    tool = data["tool_name"]
    agent = data.get("agent_type")
    arguments = data["tool_input"]
    cwd = Path(data["cwd"])
    if tool in WORKER_TOOLS:
        if agent == WORKER:
            return "allow", ""
        return "deny", f"只有 {WORKER} 子代理可以使用 {tool}。"
    if tool in ASKING_TOOLS:
        if agent == ASKING_TOOLS[tool]:
            return "allow", ""
        return "deny", f"只有 {ASKING_TOOLS[tool]} 子代理可以使用 {tool}。"
    if tool in COORDINATION_TOOLS:
        # agent_id 只出現在子代理；主對話交給 /unit-test 的 allowed-tools 決定要不要詢問。
        if agent == WORKER or "agent_id" in data:
            return "deny", f"只有主對話可以使用 {tool}。"
        return None
    if agent in ASKING_TOOLS.values():
        if tool in ("Read", "Glob", "Grep"):
            return decide_read(tool, arguments, root, cwd)
        return "deny", f"{agent} 不得使用 {tool}。"
    if agent != WORKER:
        # 驗證與確認紀錄放在 .git，任何代理都不能直接改寫。
        if tool in ("Edit", "Write"):
            path = relative_path(root, cwd, arguments["file_path"])
            if path and PurePath(path).parts[:1] == (".git",):
                return "deny", "不得直接修改 .git 裡的紀錄。"
        return None

    if tool == "Read":
        path = relative_path(root, cwd, arguments["file_path"])
        if path and SOURCE_PATH.fullmatch(path):
            return "deny", "正式原始碼請改用 read_unit_test_context 讀取。"
    if tool in ("Read", "Glob", "Grep"):
        return decide_read(tool, arguments, root, cwd)
    if tool in ("Edit", "Write"):
        path = relative_path(root, cwd, arguments["file_path"])
        if path and TEST_PATH.fullmatch(path):
            return "allow", ""
        return "deny", "只能修改 unit-test-worktrees/ 內各模組 src/test/ 的測試檔。"
    return "deny", f"{WORKER} 不得使用 {tool}。"


if __name__ == "__main__":
    run(decide)
