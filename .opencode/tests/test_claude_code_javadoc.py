from __future__ import annotations

import asyncio
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / ".claude/hooks"), str(ROOT / ".opencode/tools")]

import javadoc_guard as guard
import test_javadoc_tools
from apply_javadocs import apply
from javadoc_declarations import scan
from javadoc_fixtures import style_tool
from javadoc_worktree import JavadocError, load_state
from next_javadoc_files import BATCH_SIZE, MAX_DISPATCHES, next_files
from prepare_javadoc_workspace import prepare
from submit_javadoc import submit
from validate_javadocs import validate

WORKER = "javadoc-worker"
WORKTREE = "javadoc-worktrees/00000000-0000-0000-0000-000000000000"
SAMPLE = "src/main/java/example/Sample.java"
MODULE = "module-a/src/main/java/example/Module.java"


@pytest.fixture
def repo(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    tool = style_tool()
    monkeypatch.setattr("prepare_javadoc_workspace.prepare_style_tool", lambda *_: tool)
    monkeypatch.setattr(
        "java_environment.installed_jdks", lambda: iter([(11, Path("/jdk-11"))])
    )
    temporary, path = test_javadoc_tools.JavadocToolsTest().make_repo()
    with temporary:
        yield path


JAVADOC = {
    "Sample": "Summary.\n\n@param <T> value type",
    "greet": "Summary.\n\n@param name a name\n@return the name\n@throws IllegalArgumentException if invalid",
}


def document(repo: Path, worktree: str, path: str, *names: str) -> None:
    lines = {item.name: item.line for item in scan((repo / worktree / path).read_bytes(), path)}
    changes = [{"line": lines[name], "name": name, "javadoc": JAVADOC.get(name, "Summary.")} for name in names]
    apply(repo, {"worktree": worktree, "path": path, "changes": changes})


def paths(batch: dict[str, Any]) -> list[str]:
    return [re.findall(r"^path: (.+)$", prompt, re.M)[0] for prompt in batch["prompts"]]


def report(repo: Path, worktree: str, path: str, status: str, **extra: object) -> str:
    result = submit(repo, {"worktree": worktree, "path": path, "status": status, **extra})
    return str(result["status"])


def test_reported_results_are_used_for_validation(repo: Path) -> None:
    worktree = prepare(repo, {})["worktree"]
    target = {"worktree": worktree}
    batch = next_files(repo, target)
    assert paths(batch) == [MODULE, SAMPLE]
    assert batch["remaining_after_batch"] == 0

    document(repo, worktree, SAMPLE, "Sample")
    missing = submit(repo, {**target, "path": SAMPLE, "status": "completed"})
    assert missing["status"] == "incomplete"
    assert "greet@" in missing["message"]
    with pytest.raises(JavadocError, match="尚未回報所有檔案"):
        validate(repo, target)

    document(repo, worktree, SAMPLE, "greet")
    assert report(repo, worktree, SAMPLE, "completed") == "recorded"
    with pytest.raises(JavadocError, match="已有結果"):
        report(repo, worktree, SAMPLE, "failed", message="改變主意")
    document(repo, worktree, MODULE, "Module")
    with pytest.raises(JavadocError, match="具體原因"):
        report(repo, worktree, MODULE, "failed")
    assert report(repo, worktree, MODULE, "failed", message="證據不足") == "recorded"

    assert next_files(repo, target) == {"status": "all-reported", "completed": 1, "failed": 1}
    result = validate(repo, target)
    assert result["changed_files"] == [SAMPLE]
    assert result["failed_files"] == [{"path": MODULE, "reason": "證據不足"}]


def test_reported_conflict_replaces_missing_javadoc(repo: Path) -> None:
    worktree = prepare(repo, {"target_path": MODULE})["worktree"]
    conflict = {"line": 2, "name": "Module", "reason": "docs/rules.md:1 與程式不符"}
    wrong = {**conflict, "line": 9}
    assert report(repo, worktree, MODULE, "completed", blocked_declarations=[wrong]) == "incomplete"
    assert report(repo, worktree, MODULE, "completed", blocked_declarations=[conflict]) == "recorded"
    result = validate(repo, {"worktree": worktree})
    assert result["blocked_declarations"] == [{"path": MODULE, **conflict}]


def test_silent_workers_are_dispatched_again_then_listed_as_failed(repo: Path) -> None:
    worktree = prepare(repo, {"target_path": MODULE})["worktree"]
    target = {"worktree": worktree}
    for _ in range(MAX_DISPATCHES):
        assert paths(next_files(repo, target)) == [MODULE]
    assert next_files(repo, target) == {"status": "all-reported", "completed": 0, "failed": 1}
    assert "都沒有回報" in validate(repo, target)["failed_files"][0]["reason"]


def test_large_projects_are_dispatched_in_batches(repo: Path) -> None:
    package = repo / "src/main/java/example"
    for index in range(BATCH_SIZE):
        (package / f"Extra{index}.java").write_text("package example;\nclass Extra {}\n")
    test_javadoc_tools.command("git", "add", ".", cwd=repo)
    test_javadoc_tools.command("git", "commit", "-m", "more", cwd=repo)
    test_javadoc_tools.command("git", "push", "origin", "main", cwd=repo)
    worktree = prepare(repo, {})["worktree"]
    files = load_state(repo, worktree)["files"]
    first = next_files(repo, {"worktree": worktree})
    assert paths(first) == files[:BATCH_SIZE]
    assert first["remaining_after_batch"] == len(files) - BATCH_SIZE
    for path in paths(first):
        assert report(repo, worktree, path, "failed", message="測試") == "recorded"
    assert paths(next_files(repo, {"worktree": worktree})) == files[BATCH_SIZE:]


def decision(root: Path, agent: str | None, tool: str, **arguments: object) -> str | None:
    """agent 為 None 代表主對話；Claude Code 只在子代理附上 agent_id。"""
    data: dict[str, object] = {"tool_name": tool, "tool_input": arguments, "cwd": str(root)}
    if agent:
        data |= {"agent_type": agent, "agent_id": "a1"}
    result = guard.decide(data, root)
    return result and result[0]


def test_worker_only_reads_the_worktree(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    source = f"{WORKTREE}/{SAMPLE}"
    assert decision(root, WORKER, "Read", file_path=source) == "allow"
    assert decision(root, WORKER, "Read", file_path=str(root / source)) == "allow"
    assert decision(root, WORKER, "Glob", pattern="**/*.md", path=WORKTREE) == "allow"
    assert decision(root, WORKER, "Grep", pattern="/api", path=f"{WORKTREE}/src") == "allow"
    for path in (SAMPLE, "docs/rules.md", f"{WORKTREE}/.env", f"{WORKTREE}/../../.env", "/etc/passwd"):
        assert decision(root, WORKER, "Read", file_path=path) == "deny", path
    for path in (None, ".", "javadoc-worktrees", "/etc"):
        assert decision(root, WORKER, "Glob", pattern="*", path=path) == "deny", path
        assert decision(root, WORKER, "Grep", pattern="x", path=path) == "deny", path
    assert decision(root, WORKER, "Glob", pattern="../*", path=WORKTREE) == "deny"
    for tool in ("Edit", "Write"):
        assert decision(root, WORKER, tool, file_path=source) == "deny"


def test_worker_only_gets_its_own_tools(tmp_path: Path) -> None:
    for tool in ("Bash", "Agent", "NotebookEdit"):
        assert decision(tmp_path, WORKER, tool) == "deny"
    for tool in guard.WORKER_TOOLS:
        for agent in (WORKER, "unit-test", None):
            assert decision(tmp_path, agent, tool) == ("allow" if agent == WORKER else "deny")
    assert decision(tmp_path, None, "Bash", command="ls") is None


def test_only_the_main_conversation_coordinates(tmp_path: Path) -> None:
    for tool in guard.COORDINATION_TOOLS:
        # 主對話不直接放行：/javadoc 以外的時候仍要詢問工程師。
        assert decision(tmp_path, None, tool) is None
        for agent in (WORKER, "Explore"):
            assert decision(tmp_path, agent, tool) == "deny"
        # 用 claude --agent 啟動的主對話有 agent_type，但沒有 agent_id。
        data = {"tool_name": tool, "tool_input": {}, "cwd": str(tmp_path)}
        assert guard.decide({**data, "agent_type": "reviewer"}, tmp_path) is None
        denied = guard.decide({**data, "agent_type": WORKER}, tmp_path)
        assert denied is not None and denied[0] == "deny"


def test_compacted_worker_must_read_again_before_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    root = tmp_path.resolve()
    target = {"worktree": WORKTREE, "path": SAMPLE}
    write, write_part = "mcp__javadoc__apply_javadocs", "mcp__javadoc__submit_javadoc_part"

    def compact(agent: str) -> None:
        event = {"hook_event_name": "PreCompact", "agent_type": agent, "agent_id": "a1"}
        assert guard.decide(event, root) is None

    compact("Explore")
    assert decision(root, WORKER, write, **target) == "allow"
    compact(WORKER)
    assert decision(root, WORKER, write, **target) == "deny"
    assert decision(root, WORKER, "Read", file_path=f"{WORKTREE}/pom.xml") == "allow"
    assert decision(root, WORKER, write, **target) == "deny"
    assert decision(root, WORKER, "Read", file_path=f"{WORKTREE}/{SAMPLE}") == "allow"
    assert decision(root, WORKER, write, **target) == "allow"
    # 大檔案要重讀的是自己那一份。
    assert decision(root, WORKER, write_part, **target, part=2) == "deny"
    assert decision(root, WORKER, "mcp__javadoc__read_javadoc_part", **target, part=2) == "allow"
    assert decision(root, WORKER, write_part, **target, part=2) == "allow"
    compact(WORKER)
    assert decision(root, WORKER, write_part, **target, part=2) == "deny"


def test_settings_run_the_guard_for_every_javadoc_tool() -> None:
    settings = json.loads((ROOT / ".claude/settings.json").read_text("utf-8"))
    matchers = [
        entry["matcher"]
        for entry in settings["hooks"]["PreToolUse"]
        if any("javadoc_guard.py" in hook["command"] for hook in entry["hooks"])
    ]
    for tool in [*guard.WORKER_TOOLS, *guard.COORDINATION_TOOLS, "Read", "Glob", "Grep", "Edit", "Write", "Bash", "Agent"]:
        assert any(re.fullmatch(matcher, tool) for matcher in matchers), tool
    [compact] = settings["hooks"]["PreCompact"]
    assert "matcher" not in compact
    assert "javadoc_guard.py" in compact["hooks"][0]["command"]


def header(file: str) -> str:
    return (ROOT / file).read_text("utf-8").split("---\n")[1]


def test_agents_and_guard_match_the_mcp_server() -> None:
    pytest.importorskip("mcp")
    import javadoc_mcp

    provided = {f"mcp__javadoc__{tool.name}" for tool in asyncio.run(javadoc_mcp.server.list_tools())}
    assert guard.WORKER_TOOLS | guard.COORDINATION_TOOLS == provided
    for file, owned in (
        (".claude/agents/javadoc-worker.md", guard.WORKER_TOOLS),
        (".claude/commands/javadoc.md", guard.COORDINATION_TOOLS),
    ):
        assert set(re.findall(r"mcp__javadoc__\w+", header(file))) == owned


def test_coordination_needs_only_one_layer_of_subagents() -> None:
    """有些環境只准一層子代理；協調者自己也是子代理時就派不出工作。"""
    command = header(".claude/commands/javadoc.md")
    assert "context:" not in command
    assert "Agent(javadoc-worker)" in command
    assert "Agent" not in header(".claude/agents/javadoc-worker.md")
