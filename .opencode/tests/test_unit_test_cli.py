"""專案討論串沒有 MCP 與 hook；確認改用檔案交換時，檢查照樣由工具執行。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("mcp")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import unit_test_cli as cli
import unit_test_spec
from unit_test_mcp import server
from unit_test_worktree import write_record, brief_file

NAME = "com.example.OrderId"
RELATIVE = "unit-test-worktrees/orderid-1"


def git(repo: Path, *arguments: str) -> None:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    subprocess.run(["git", "-C", str(repo), *identity, *arguments], check=True, capture_output=True)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = (tmp_path / "project").resolve()
    source = repo / "src/main/java/com/example/OrderId.java"
    source.parent.mkdir(parents=True)
    source.write_text("package com.example;\npublic class OrderId {}\n", encoding="utf-8")
    (repo / "pom.xml").write_text("<project/>", encoding="utf-8")
    (repo / ".gitignore").write_text("unit-test-worktrees/\n", encoding="utf-8")
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    git(repo, "worktree", "add", "-q", "--detach", RELATIVE)
    write_record(brief_file(repo / RELATIVE), {"target_class": NAME})
    (repo / f"{RELATIVE}.files").mkdir()
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(repo))
    return repo


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    """記下實際執行的工具；結果依序取自 results。"""
    made: list[tuple[str, dict[str, Any]]] = []

    def fake(tool: str, arguments: dict[str, Any]) -> str:
        made.append((tool, arguments))
        return json.dumps({"status": RESULTS.pop(0)})

    RESULTS.clear()
    monkeypatch.setattr(cli, "call", fake)
    return made


RESULTS: list[str] = []
CLOCK = [10**18]


def put(project: Path, name: str, text: str = "{}") -> Path:
    """寫入檔案並讓時間往前走，不依賴檔案系統的時間精度。"""
    path = project / f"{RELATIVE}.files" / name
    path.write_text(text, encoding="utf-8")
    later(path)
    return path


def later(path: Path) -> None:
    CLOCK[0] = max(CLOCK[0], *(item.stat().st_mtime_ns for item in path.parent.iterdir())) + 10**9
    os.utime(path, ns=(CLOCK[0], CLOCK[0]))


def respond(project: Path) -> None:
    later(project / f"{RELATIVE}.files/response.json")


def test_nothing_runs_without_a_new_request(project: Path, calls) -> None:
    assert cli.run_round(project, RELATIVE)["status"] == "no-request"
    put(project, "validate.json")
    RESULTS.append("test-failed")
    assert cli.run_round(project, RELATIVE)["next"] == "continue"
    respond(project)
    assert cli.run_round(project, RELATIVE)["status"] == "no-request"
    assert calls == [("validate_unit_test", {"target_class": NAME, "worktree": RELATIVE})]


def test_newest_request_wins_so_a_returned_report_can_go_back_to_validation(project: Path, calls) -> None:
    put(project, "validate.json")
    put(project, "submit.json")
    RESULTS.extend(["invalid-report", "validation-passed"])
    cli.run_round(project, RELATIVE)
    respond(project)
    put(project, "validate.json")
    cli.run_round(project, RELATIVE)
    assert [tool for tool, _ in calls] == ["submit_unit_test", "validate_unit_test"]


def test_worker_cannot_choose_another_class_or_worktree(project: Path, calls) -> None:
    put(project, "submit.json", '{"target_class": "com.example.Other", "worktree": "elsewhere"}')
    RESULTS.append("test-committed")
    result = cli.run_round(project, RELATIVE)
    assert result["next"] == "done"
    assert calls[0][1] == {"target_class": NAME, "worktree": RELATIVE}
    assert not (project / f"{RELATIVE}.files/submit.json").exists()


def test_invalid_json_goes_back_to_the_worker(project: Path, calls) -> None:
    put(project, "validate.json", "{oops")
    assert cli.run_round(project, RELATIVE)["status"] == "invalid-request"
    assert calls == []


def test_arguments_are_checked_like_the_mcp_tools(project: Path) -> None:
    put(project, "validate.json", '{"test_cases": [{"id": "X"}]}')
    assert cli.run_round(project, RELATIVE)["status"] == "invalid-request"
    response = json.loads((project / f"{RELATIVE}.files/response.json").read_text("utf-8"))
    assert "test_cases.0.id" in response["message"]


def test_changes_outside_the_worktree_stop_the_class(project: Path, calls) -> None:
    put(project, "validate.json")
    (project / "src/main/java/com/example/OrderId.java").write_text("broken", encoding="utf-8")
    result = cli.run_round(project, RELATIVE)
    assert (result["status"], result["next"]) == ("unexpected-file-changes", "stop")
    assert calls == []


def test_only_coordination_tools_run_directly() -> None:
    import asyncio

    provided = {tool.name for tool in asyncio.run(server.list_tools())}
    assert set(cli.COORDINATION_TOOLS) <= provided
    assert not {"validate_unit_test", "submit_unit_test"} & set(cli.COORDINATION_TOOLS)


def test_mirror_is_only_for_cloud_and_keeps_existing_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("CLAUDE_CODE_REMOTE", raising=False)
    monkeypatch.setenv("MVNW_REPOURL", "https://example.com/own")
    settings = tmp_path / ".m2/settings.xml"
    cli.use_cloud_mirror()
    assert not settings.exists()
    monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
    cli.use_cloud_mirror()
    assert cli.MIRROR in settings.read_text("utf-8")
    assert os.environ["MVNW_REPOURL"] == "https://example.com/own"
    settings.write_text("own", encoding="utf-8")
    cli.use_cloud_mirror()
    assert settings.read_text("utf-8") == "own"


MESSAGE = "cmsg_01Abc"


@pytest.fixture
def asked(project: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setattr(unit_test_spec, "account", lambda _repo: "GitHub 帳號 someone")
    source = "src/main/java/com/example/OrderId.java"
    (project / source).write_text(
        "public class OrderId {\n    // 推測：最多 64 字\n    void check() {}\n}\n", encoding="utf-8"
    )
    return cli.ask(project, {
        "capability": "order", "topic": "編號長度", "given": "編號有 65 個字", "when": "建立訂單",
        "outcomes": ["拒絕", "接受"], "current": "拒絕", "code": f"{source}#check",
        "gap": "沒寫上限", "guess": "最多 64 字",
    })


def test_thread_answer_records_the_message(project: Path, asked: dict[str, Any]) -> None:
    assert asked["choices"][1] == "拒絕"
    result = cli.answer(project, asked["question"], 1, "", MESSAGE)
    assert (result["status"], result["guess"]) == ("written", "confirmed")
    text = (project / "openspec/specs/order/spec.md").read_text("utf-8")
    assert f"訊息 {MESSAGE}，由 AI 轉記，工具沒有核對" in text
    assert "推測" not in (project / "src/main/java/com/example/OrderId.java").read_text("utf-8")
    with pytest.raises(cli.RequestError, match="沒有等待回答"):
        cli.answer(project, asked["question"], 1, "", MESSAGE)


@pytest.mark.parametrize(
    ("choice", "own", "message", "problem"),
    [
        (1, "", "Justin 說可以", "訊息編號"),
        (9, "", MESSAGE, "1 到 4"),
        (1, "其實要看情況", MESSAGE, "只有選"),
    ],
)
def test_unclear_thread_answers_are_refused(
    project: Path, asked: dict[str, Any], choice: int, own: str, message: str, problem: str
) -> None:
    with pytest.raises(cli.RequestError, match=problem):
        cli.answer(project, asked["question"], choice, own, message)
    assert not (project / "openspec").exists()


def test_question_is_checked_again_before_writing(project: Path, asked: dict[str, Any]) -> None:
    (project / "src/main/java/com/example/OrderId.java").write_text("class OrderId { void check() {} }")
    with pytest.raises(cli.RequestError, match="過時"):
        cli.answer(project, asked["question"], 1, "", MESSAGE)
