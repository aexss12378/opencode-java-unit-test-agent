"""大檔案的 Javadoc 流程：分份、交回、檢查、寫回。"""

from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / ".opencode/tools"), str(ROOT / ".opencode/tests")]

import test_javadoc_tools
from java_parts import MAX_CHARACTERS, size
from javadoc_declarations import strip_javadocs
from javadoc_fixtures import style_tool
from javadoc_worktree import JavadocError
from next_javadoc_files import MAX_DISPATCHES, next_files
from prepare_javadoc_workspace import prepare
from read_javadoc_part import read
from submit_javadoc_part import submit
from validate_javadocs import validate

BIG = "src/main/java/example/Big.java"


def big_source() -> str:
    filler = "    total += amount * 31 + amount / 7 - 5;\n" * 40
    methods = "".join(
        f"  public int step{n}(int amount) {{\n{filler}    return {f'step{n - 1}(amount)' if n else 'total'};\n  }}\n"
        for n in range(80)
    )
    return (
        "package example;\n\npublic class Big {\n  private int total;\n"
        f"{methods}  /** 舊的說明 */\n  void internal() {{}}\n}}\n"
    )


@pytest.fixture
def worktree(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Path, str]]:
    tool = style_tool()
    monkeypatch.setattr("prepare_javadoc_workspace.prepare_style_tool", lambda *_: tool)
    monkeypatch.setattr("java_environment.installed_jdks", lambda: iter([(11, Path("/jdk-11"))]))
    temporary, repo = test_javadoc_tools.JavadocToolsTest().make_repo()
    with temporary:
        (repo / BIG).write_text(big_source(), encoding="utf-8")
        for arguments in (("add", "."), ("commit", "-m", "big"), ("push", "origin", "main")):
            subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True)
        yield repo, prepare(repo, {"target_path": BIG})["worktree"]


def numbers(batch: dict[str, Any]) -> list[int]:
    return [int(re.findall(r"^part: (\d+)$", prompt, re.M)[0]) for prompt in batch["prompts"]]


def targets(brief: str) -> list[tuple[str, int]]:
    section = brief.split("## 要處理的宣告")[1].split("\n## ")[0]
    return [(name, int(line)) for name, line in re.findall(r"^### (\S+)@(\d+)$", section, re.M)]


def javadoc(name: str) -> str:
    if name == "Big":
        return "Steps."
    return f"Runs {name}.\n\n@param amount the amount\n@return the result of {name}"


def changes(items: list[tuple[str, int]]) -> list[dict[str, object]]:
    return [
        {"line": line, "name": name, "javadoc": javadoc(name)}
        for name, line in items
        if name != "internal"
    ]


def test_large_file_is_written_in_parts(worktree: tuple[Path, str]) -> None:
    repo, name = worktree
    target = {"worktree": name}
    file = repo / name / BIG
    seen: list[tuple[str, int]] = []
    briefs = []
    while (batch := next_files(repo, target))["status"] == "dispatch":
        for number in numbers(batch):
            part = {**target, "path": BIG, "part": number}
            brief = read(repo, part)["brief"]
            assert size(brief) <= MAX_CHARACTERS
            briefs.append(brief)
            items = targets(brief)
            seen += items
            # 全部份都完成以前不動檔案，行號才不會變。
            assert file.read_text(encoding="utf-8") == big_source()
            assert submit(repo, {**part, "changes": changes(items)}) == {"status": "recorded"}
    assert batch == {"status": "all-reported", "completed": 1, "failed": 0}
    assert len(briefs) > 2
    assert sorted(seen) == sorted({*seen})
    assert {item[0] for item in seen} == {"Big", "internal", *(f"step{n}" for n in range(80))}
    # 後寫的看得到先寫好的說明，型別最後寫。
    assert any("@return the result of step" in brief for brief in briefs)
    assert targets(briefs[-1]) == [("Big", 3)]
    assert "Runs step79." in briefs[-1]

    result = validate(repo, target)
    assert result["changed_files"] == [BIG]
    assert result["failed_files"] == []
    written = file.read_bytes()
    assert strip_javadocs(written, BIG) == strip_javadocs(big_source().encode(), BIG)
    assert written.count(b"@return the result of step") == 80
    assert "舊的說明".encode() in written


def test_problems_use_original_lines_and_drafts_are_kept(worktree: tuple[Path, str]) -> None:
    repo, name = worktree
    [number] = numbers(next_files(repo, {"worktree": name}))[:1]
    part = {"worktree": name, "path": BIG, "part": number}
    items = [item for item in targets(read(repo, part)["brief"]) if item[0] != "internal"]
    first = submit(repo, {**part, "changes": changes(items[:-1])})
    assert first["status"] == "incomplete"
    # 只列出這一份漏掉的，而且是原始檔案的行號。
    assert re.findall(r"\w+@\d+", first["message"]) == [f"{items[-1][0]}@{items[-1][1]}"]
    again = read(repo, part)["brief"]
    assert f"{items[0][0]}@{items[0][1]}" in again.split("已交")[1]
    with pytest.raises(JavadocError, match="不是這一份"):
        submit(repo, {**part, "changes": changes([("step999", 1)])})
    assert submit(repo, {**part, "changes": changes(items[-1:])}) == {"status": "recorded"}
    with pytest.raises(JavadocError, match="已有結果"):
        read(repo, part)


def test_unfinished_part_does_not_discard_the_others(worktree: tuple[Path, str]) -> None:
    repo, name = worktree
    target = {"worktree": name}
    lost: list[tuple[str, int]] = []
    conflict: tuple[str, int] | None = None
    dispatched: dict[int, int] = {}
    while (batch := next_files(repo, target))["status"] == "dispatch":
        for number in numbers(batch):
            dispatched[number] = dispatched.get(number, 0) + 1
            part = {**target, "path": BIG, "part": number}
            items = targets(read(repo, part)["brief"])
            if not lost or items == lost:
                lost = items
                continue
            blocked = []
            if conflict is None and items[0][0].startswith("step"):
                conflict = items.pop(0)
                blocked = [{"line": conflict[1], "name": conflict[0], "reason": "規格不符"}]
            assert submit(
                repo, {**part, "changes": changes(items), "blocked_declarations": blocked}
            ) == {"status": "recorded"}
    assert max(dispatched.values()) == MAX_DISPATCHES
    result = validate(repo, target)
    assert result["changed_files"] == [BIG]
    [failure] = result["failed_files"]
    assert "都沒有回報" in failure["reason"]
    assert failure["reason"].count("@") == len(lost)
    assert conflict is not None
    [reported] = result["blocked_declarations"]
    assert reported["name"] == conflict[0]
    written = (repo / name / BIG).read_text(encoding="utf-8")
    assert f"Runs {lost[0][0]}." not in written
    assert written.splitlines()[reported["line"] - 1].startswith(f"  public int {conflict[0]}(")


def test_small_files_keep_the_whole_file_flow(worktree: tuple[Path, str]) -> None:
    repo, _ = worktree
    small = "src/main/java/example/Sample.java"
    name = prepare(repo, {"target_path": small})["worktree"]
    assert next_files(repo, {"worktree": name})["prompts"] == [f"worktree: {name}\npath: {small}"]
    with pytest.raises(JavadocError, match="沒有分份"):
        read(repo, {"worktree": name, "path": small, "part": 1})
