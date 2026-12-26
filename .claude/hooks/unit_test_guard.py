"""限制 /unit-test、/unit-test-spec 與 /unit-test-why 代理的檔案與工具範圍；其他代理只擋專用的工具。

子代理 frontmatter 的 permissionMode 會被主對話的 acceptEdits、auto 等模式蓋過，
所以路徑限制必須放在這裡。任何例外都以非零結束，由 settings.json 轉成拒絕。
"""

from __future__ import annotations

import re
from pathlib import Path, PurePath
from typing import Any

from agent_guard import relative_path, run, secret_file

WORKER = "unit-test"
ORCHESTRATOR = "unit-test-orchestrator"
SPEC_WRITER = "unit-test-spec"
REASON_WRITER = "unit-test-why"
MCP_PREFIX = "mcp__unit-test__"
ORCHESTRATOR_TOOLS = {
    f"{MCP_PREFIX}rank_unit_test_targets",
    f"{MCP_PREFIX}plan_unit_tests",
    f"{MCP_PREFIX}read_unit_test_specs",
    f"{MCP_PREFIX}prepare_unit_test_workspaces",
}
# 只有指定的代理能呼叫，其他代理與主對話一律拒絕。
RESTRICTED_TOOLS = {
    f"{MCP_PREFIX}read_unit_test_brief": WORKER,
    f"{MCP_PREFIX}read_unit_test_context": WORKER,
    f"{MCP_PREFIX}validate_unit_test": WORKER,
    f"{MCP_PREFIX}submit_unit_test": WORKER,
    f"{MCP_PREFIX}review_unit_test_survivors": ORCHESTRATOR,
    f"{MCP_PREFIX}publish_unit_test": ORCHESTRATOR,
    f"{MCP_PREFIX}ask_spec_question": SPEC_WRITER,
    f"{MCP_PREFIX}find_rule_changes": REASON_WRITER,
    f"{MCP_PREFIX}record_rule_change": REASON_WRITER,
}
SOURCE_PATH = re.compile(r"(?:.+/)?src/main/java/.+")
TEST_PATH = re.compile(r"unit-test-worktrees/[^/]+/src/test/.+")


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
    if tool in RESTRICTED_TOOLS:
        if agent == RESTRICTED_TOOLS[tool]:
            return "allow", ""
        return "deny", f"只有 {RESTRICTED_TOOLS[tool]} 代理可以使用 {tool}。"
    if agent not in (WORKER, ORCHESTRATOR, SPEC_WRITER, REASON_WRITER):
        return None

    arguments = data["tool_input"]
    cwd = Path(data["cwd"])
    if agent == WORKER and tool == "Read":
        path = relative_path(root, cwd, arguments["file_path"])
        if path and SOURCE_PATH.fullmatch(path):
            return "deny", "正式原始碼請改用 read_unit_test_context 讀取。"
    if tool in ("Read", "Glob", "Grep"):
        return decide_read(tool, arguments, root, cwd)
    if agent == WORKER and tool in ("Edit", "Write"):
        path = relative_path(root, cwd, arguments["file_path"])
        if path and TEST_PATH.fullmatch(path):
            return "allow", ""
        return "deny", "只能修改 unit-test-worktrees/*/src/test/** 的測試檔。"
    if agent == ORCHESTRATOR:
        if tool in ORCHESTRATOR_TOOLS:
            return "allow", ""
        # 子代理 tools 欄位的 Agent(類型) 限制不生效，所以在這裡檢查。
        if tool == "Agent" and arguments.get("subagent_type") == WORKER:
            return "allow", ""
    return "deny", f"{agent} 不得使用 {tool}。"


if __name__ == "__main__":
    run(decide)
