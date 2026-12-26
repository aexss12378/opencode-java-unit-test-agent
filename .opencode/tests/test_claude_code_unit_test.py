from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / ".claude/hooks"), str(ROOT / ".opencode/tools")]
WORKTREE = "unit-test-worktrees/orderid-1"
TEST_FILE = f"{WORKTREE}/src/test/java/com/example/OrderIdTest.java"


def load(name: str, path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    # pydantic 要從 sys.modules 找到模組，才能解析型別註記。
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


guard = load("unit_test_guard", ".claude/hooks/unit_test_guard.py")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = (tmp_path / "project").resolve()
    (root / WORKTREE / "src/test/java").mkdir(parents=True)
    (root / WORKTREE / "src/main/java").mkdir(parents=True)
    return root


def decision(root: Path, agent: str | None, tool: str, **arguments) -> str | None:
    """agent 為 None 代表主對話；Claude Code 只在子代理附上 agent_id。"""
    data = {"tool_name": tool, "tool_input": arguments, "cwd": str(root)}
    if agent:
        data |= {"agent_type": agent, "agent_id": "a1"}
    result = guard.decide(data, root)
    return result and result[0]


@pytest.mark.parametrize("tool", ["Edit", "Write"])
def test_worker_can_only_edit_test_files(project: Path, tool: str) -> None:
    assert decision(project, "unit-test", tool, file_path=TEST_FILE) == "allow"
    assert (
        decision(project, "unit-test", tool, file_path=str(project / TEST_FILE))
        == "allow"
    )
    for path in (
        f"{WORKTREE}/src/main/java/OrderId.java",
        f"{WORKTREE}/pom.xml",
        f"{WORKTREE}/src/test/../main/OrderId.java",
        "src/test/java/OrderIdTest.java",
        "/tmp/OrderIdTest.java",
    ):
        assert decision(project, "unit-test", tool, file_path=path) == "deny", path


def test_worker_cannot_edit_through_symlink(project: Path) -> None:
    (project / WORKTREE / "src/test/java/link").symlink_to(
        project / WORKTREE / "src/main/java"
    )
    path = f"{WORKTREE}/src/test/java/link/OrderId.java"
    assert decision(project, "unit-test", "Write", file_path=path) == "deny"


@pytest.mark.parametrize("agent", ["unit-test", "unit-test-spec", "unit-test-why"])
def test_reads_stay_inside_project(project: Path, agent: str) -> None:
    assert decision(project, agent, "Read", file_path="docs/rules.md") == "allow"
    assert decision(project, agent, "Read", file_path=".env.example") == "allow"
    assert decision(project, agent, "Glob", pattern="src/**/*.java") == "allow"
    assert decision(project, agent, "Grep", pattern="/etc", path="src") == "allow"
    for path in (".env", f"{WORKTREE}/.env.local", "../other", "/etc/passwd"):
        assert decision(project, agent, "Read", file_path=path) == "deny", path
    assert decision(project, agent, "Glob", pattern="/etc/*") == "deny"
    assert decision(project, agent, "Glob", pattern="../*") == "deny"
    assert decision(project, agent, "Grep", pattern="x", path="/etc") == "deny"


def test_worker_reads_production_source_only_through_context_tool(project: Path) -> None:
    for path in (
        f"{WORKTREE}/src/main/java/com/example/OrderId.java",
        "src/main/java/com/example/OrderId.java",
    ):
        assert decision(project, "unit-test", "Read", file_path=path) == "deny"
        assert decision(project, None, "Read", file_path=path) is None
    for path in (TEST_FILE, f"{WORKTREE}/pom.xml", "src/main/resources/application.yml"):
        assert decision(project, "unit-test", "Read", file_path=path) == "allow"


def test_worker_only_gets_its_own_tools(project: Path) -> None:
    for tool in ("Bash", "Agent", "NotebookEdit"):
        assert decision(project, "unit-test", tool) == "deny"
    for tool in guard.WORKER_TOOLS:
        for agent in ("unit-test", "Explore", None):
            assert decision(project, agent, tool) == ("allow" if agent == "unit-test" else "deny")


@pytest.mark.parametrize("owner", ["unit-test-spec", "unit-test-why"])
def test_asking_agents_can_only_read_and_ask(project: Path, owner: str) -> None:
    for tool, allowed in guard.ASKING_TOOLS.items():
        assert decision(project, owner, tool) == ("allow" if owner == allowed else "deny")
        for agent in ("unit-test", "Explore", None):
            assert decision(project, agent, tool) == "deny"
    # 規格與原因只能由工具依工程師的回答寫入，AI 自己不能改。
    for tool in ("Edit", "Write"):
        assert decision(project, owner, tool, file_path="docs/rules.md") == "deny"
    for tool in ("Bash", "Agent", *guard.WORKER_TOOLS, *guard.COORDINATION_TOOLS):
        assert decision(project, owner, tool) == "deny"


def test_only_the_main_conversation_coordinates(project: Path) -> None:
    for tool in guard.COORDINATION_TOOLS:
        # 主對話不直接放行：/unit-test 以外的時候仍要詢問工程師。
        assert decision(project, None, tool) is None
        for agent in ("unit-test", "Explore"):
            assert decision(project, agent, tool) == "deny"
    # 用 claude --agent 啟動的主對話有 agent_type，但沒有 agent_id。
    data = {"tool_name": tool, "tool_input": {}, "cwd": str(project)}
    assert guard.decide({**data, "agent_type": "reviewer"}, project) is None
    assert guard.decide({**data, "agent_type": "unit-test"}, project)[0] == "deny"


def test_nobody_edits_the_records_in_git(project: Path) -> None:
    record = ".git/worktrees/orderid-1/opencode-unit-test-survivor-review.json"
    for agent in (None, "Explore", "unit-test"):
        for tool in ("Edit", "Write"):
            assert decision(project, agent, tool, file_path=record) == "deny"
    assert decision(project, None, "Write", file_path="src/main/java/OrderId.java") is None
    assert decision(project, None, "Write", file_path=".gitignore") is None


def test_other_agents_keep_normal_permissions(project: Path) -> None:
    assert decision(project, None, "Bash", command="ls") is None
    assert decision(project, "Explore", "Read", file_path=".env") is None


@pytest.mark.parametrize("stdin", ["not json", "{}"])
def test_hook_blocks_when_guard_fails(stdin: str) -> None:
    settings = json.loads((ROOT / ".claude/settings.json").read_text("utf-8"))
    command = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    result = subprocess.run(
        ["sh", "-c", command],
        input=stdin,
        env={**os.environ, "CLAUDE_PROJECT_DIR": str(ROOT)},
        capture_output=True,
        text=True,
        check=False,
    )
    # Claude Code 只有在結束碼為 2 時才會擋下工具。
    assert result.returncode == 2


def test_agents_only_list_tools_the_mcp_server_provides() -> None:
    pytest.importorskip("mcp")
    module = load("unit_test_mcp", ".opencode/tools/unit_test_mcp.py")
    provided = {f"mcp__unit-test__{tool.name}" for tool in asyncio.run(module.server.list_tools())}
    files = (
        ".claude/agents/unit-test.md",
        ".claude/agents/unit-test-spec.md",
        ".claude/agents/unit-test-why.md",
        ".claude/commands/unit-test.md",
    )
    listed = {
        name
        for file in files
        for name in re.findall(
            r"mcp__unit-test__\w+", (ROOT / file).read_text("utf-8").split("---\n")[1]
        )
    }
    known = guard.WORKER_TOOLS | guard.COORDINATION_TOOLS | set(guard.ASKING_TOOLS)
    assert listed == provided == known


def test_coordination_needs_only_one_layer_of_subagents() -> None:
    """有些環境只准一層子代理；協調者自己也是子代理時就派不出工作。"""
    command = (ROOT / ".claude/commands/unit-test.md").read_text("utf-8").split("---\n")[1]
    assert "context:" not in command
    assert "Agent(unit-test)" in command
    worker = (ROOT / ".claude/agents/unit-test.md").read_text("utf-8").split("---\n")[1]
    assert "Agent" not in worker


@pytest.fixture
def mcp_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    module = load("mcp_backend", ".opencode/tools/mcp_backend.py")
    monkeypatch.setattr(module, "TOOLS", tmp_path)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    return module


def test_mcp_passes_payload_to_backend(mcp_server, tmp_path: Path) -> None:
    (tmp_path / "echo.py").write_text(
        "import json,sys; print(json.dumps({'argv': sys.argv[1:], 'input': json.load(sys.stdin)}))"
    )
    result = asyncio.run(mcp_server.run_backend("echo.py", {"名稱": "值"}))
    assert json.loads(result) == {
        "argv": ["--repo", str(tmp_path.resolve())],
        "input": {"名稱": "值"},
    }


def test_mcp_reports_invalid_backend_output(mcp_server, tmp_path: Path) -> None:
    (tmp_path / "broken.py").write_text("import sys; sys.exit('壞掉了')")
    result = json.loads(asyncio.run(mcp_server.run_backend("broken.py", {})))
    assert result["status"] == "tool-error"
    assert result["exit_code"] == 1
    assert "壞掉了" in result["stderr"]


def test_mcp_cancel_stops_backend(mcp_server, tmp_path: Path) -> None:
    (tmp_path / "slow.py").write_text(
        "import pathlib, signal, sys, time\n"
        "def stop(*_):\n"
        "    pathlib.Path('stopped').touch()\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, stop)\n"
        "pathlib.Path('started').touch()\n"
        "time.sleep(60)\n"
    )

    async def wait_for(path: Path) -> None:
        while not path.exists():
            await asyncio.sleep(0.02)

    async def cancel() -> None:
        task = asyncio.create_task(mcp_server.run_backend("slow.py", {}))
        await asyncio.wait_for(wait_for(tmp_path / "started"), 10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.wait_for(wait_for(tmp_path / "stopped"), 10)

    asyncio.run(cancel())
