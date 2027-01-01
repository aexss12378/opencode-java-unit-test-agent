"""工程師確認過的規則要連到對應方法的 Javadoc，而且由工具產生。"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / ".opencode/tools"), str(ROOT / ".opencode/tests")]

import test_javadoc_tools
from java_environment import installed_jdks
from javadoc_declarations import scan
from javadoc_fixtures import style_tool
from javadoc_rules import confirmed_rules, link_rules
from javadoc_style import check_style
from javadoc_worktree import run_command
from next_javadoc_files import next_files
from prepare_javadoc_workspace import prepare
from unit_test_spec import SpecQuestion, add_scenario
from validate_javadocs import validate

PATH = "src/main/java/example/Loan.java"
SOURCE = """package example;

/** Loans. */
public class Loan {
  /** Borrows a book. */
  public void borrow() {}

  /**
   * Returns a fee.
   *
   * @param days late days
   * @return the fee
   * @see "openspec/specs/loan/spec.md：已刪除的規則"
   */
  public int fee(int days) {
    return days;
  }

  /** Untouched.  */
  public void other() {}

  public void bare() {}
}
"""


def question(method: str, given: str) -> SpecQuestion:
    return {
        "capability": "loan", "topic": "借書", "given": given, "when": "借書",
        "outcomes": ["拒絕", "允許"], "current": "拒絕", "code": f"{PATH}#{method}", "gap": "沒寫", "guess": "",
    }


def write_specs(root: Path) -> None:
    # 用正式工具寫規格，格式改變時這裡會跟著失敗。
    add_scenario(root, question("borrow", '逾期 2 筆 <含> "今天" */'), "拒絕")
    add_scenario(root, question("bare", "沒有說明"), "拒絕")


def test_links_follow_the_specification(tmp_path: Path) -> None:
    write_specs(tmp_path)
    rules = confirmed_rules(tmp_path, PATH)
    assert [rule.method for rule in rules] == ["borrow", "bare"]
    assert confirmed_rules(tmp_path, "src/main/java/example/Other.java") == []

    linked = link_rules(SOURCE.encode(), PATH, rules, "utf-8")
    text = linked.decode()
    see = "@see \"openspec/specs/loan/spec.md：逾期 2 筆 &lt;含&gt; '今天' *&#47;，借書\""
    assert f"   * Borrows a book.\n   *\n   * {see}\n   */" in text
    assert "已刪除的規則" not in text
    assert "@return the fee\n   */" in text
    assert "  /** Untouched.  */\n" in text
    assert "沒有說明" not in text
    assert link_rules(linked, PATH, rules, "utf-8") == linked

    (tmp_path / "Loan.java").write_bytes(linked)
    found = check_style(tmp_path, ["Loan.java"], style_tool(), run_command)["Loan.java"]
    assert {item["line"] for item in found} == {
        item.line for item in scan(linked, PATH) if item.name == "bare"
    }
    home = next(home for version, home in installed_jdks() if version >= 11)
    result = subprocess.run(
        [str(home / "bin/javadoc"), "-Xdoclint:all,-missing", "-quiet", "-encoding", "UTF-8",
         "-d", str(tmp_path / "out"), str(tmp_path / "Loan.java")],
        capture_output=True, text=True, check=False, env=dict(os.environ),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "warning" not in result.stderr


def test_characters_missing_from_the_encoding_become_entities(tmp_path: Path) -> None:
    add_scenario(tmp_path, question("borrow", "库存不足"), "拒絕")
    linked = link_rules(SOURCE.encode(), PATH, confirmed_rules(tmp_path, PATH), "cp950")
    assert "&#24211;" in linked.decode("utf-8")
    linked.decode().encode("cp950")


def test_workflow_lists_rules_and_keeps_reported_lines_correct(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tool = style_tool()
    monkeypatch.setattr("prepare_javadoc_workspace.prepare_style_tool", lambda *_: tool)
    monkeypatch.setattr("java_environment.installed_jdks", lambda: iter([(11, Path("/jdk-11"))]))
    temporary, repo = test_javadoc_tools.JavadocToolsTest().make_repo()
    with temporary:
        (repo / PATH).write_text(SOURCE, encoding="utf-8")
        write_specs(repo)
        for arguments in (("add", "."), ("commit", "-m", "spec"), ("push", "origin", "main")):
            subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True)
        name = prepare(repo, {"target_path": PATH})["worktree"]
        prompt = next_files(repo, {"worktree": name})["prompts"][0]
        assert "工程師確認過的規則：\n- borrow：openspec/specs/loan/spec.md:" in prompt

        bare = next(item for item in scan(SOURCE.encode(), PATH) if item.name == "bare")
        outcome: dict[str, Any] = {
            "path": PATH,
            "status": "completed",
            "blocked_declarations": [{"line": bare.line, "name": "bare", "reason": "衝突"}],
        }
        result = validate(repo, {"worktree": name, "file_results": [outcome]})
        assert result["changed_files"] == [PATH], result
        written = (repo / name / PATH).read_bytes()
        moved = next(item for item in scan(written, PATH) if item.name == "bare")
        assert moved.line != bare.line
        assert result["blocked_declarations"][0]["line"] == moved.line
