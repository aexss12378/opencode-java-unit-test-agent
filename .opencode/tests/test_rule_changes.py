"""確認改掉規則卻沒留下原因時會被擋下，而且原因只能由工程師決定。"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path, PurePosixPath
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".opencode/tools"))

import check_rule_changes as checker
from change_records import why
from rule_change_record import (
    ACCEPT,
    ARCHIVE,
    MISTAKE,
    OWN_REASON,
    reason_text,
    save_reason,
    selected_rules,
)
from unit_test_worktree import write_record

SOURCE = "src/main/java/example/Foo.java"
TEST = "src/test/java/example/FooTest.java"
OLD = "UT-001 已有 5 本時拒絕"
RULE = "example.FooTest#rejects"
PROPOSAL = f"{ARCHIVE}/2026-01-01-limit/proposal.md"


def source_of(title: str = OLD, method: str = "rejects") -> str:
    return f"""class FooTest {{
    @Test
    @DisplayName("{title}")
    void {method}() {{
    }}

    // UT-002 沒有標題時用註解
    @Test
    void allows() {{
    }}

    void helper() {{
    }}
}}
"""


class Project:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.git("init", "-q", "-b", "base")
        self.git("config", "user.name", "王小明")
        self.commit({SOURCE: "class Foo { int limit = 5; }", TEST: source_of()})
        self.git("checkout", "-q", "-b", "work")

    def git(self, *arguments: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
             "-c", "commit.gpgSign=false", *arguments],
            cwd=self.root, check=True, capture_output=True,
        )

    def commit(self, files: dict[str, str]) -> None:
        for path, content in files.items():
            file = self.root / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(content, encoding="utf-8")
        self.git("add", "--all")
        self.git("commit", "-qm", "change")

    def problems(self, *results: tuple) -> dict[str, list[str]]:
        """`results` 依序是舊測試跑新程式、舊測試跑舊程式的結果。"""
        with (
            patch.object(checker, "run_rules", side_effect=list(results)) as self.runs,
        ):
            found = checker.find_changes(self.root, "base")
        self.found = found
        return {item["rule"]: item["problems"] for item in found["rules"]}


ROOT_MODULE = PurePosixPath(".")
FAILED = ({(ROOT_MODULE, "example.FooTest"): {"rejects"}}, [])
PASSED: tuple = ({}, [])


@pytest.fixture
def project(tmp_path: Path) -> Project:
    return Project(tmp_path)


def test_rule_text_comes_from_the_test() -> None:
    assert checker.rule_titles(source_of()) == {
        "rejects": OLD,
        "allows": "UT-002 沒有標題時用註解",
    }


def test_changed_rule_needs_new_title_and_reason(project: Project) -> None:
    project.commit({SOURCE: "class Foo { int limit = 7; }"})
    assert len(project.problems(FAILED, PASSED)[RULE]) == 2

    project.commit({TEST: source_of("UT-001 已有 7 本時拒絕")})
    assert project.problems(FAILED, PASSED) == {RULE: ["沒有留下修改原因"]}
    assert "`example.FooTest#rejects`" in checker.report(project.found)

    project.commit({PROPOSAL: f"## Why\n\n讀者反映不夠用\n\n## What Changes\n\n- `{RULE}`\n"})
    assert project.problems(FAILED, PASSED) == {RULE: []}


@pytest.mark.parametrize(
    "text",
    [
        f"## Why\n\n<!-- 原因 -->\n\n## What Changes\n\n- `{RULE}`\n",
        f"## What Changes\n\n- `{RULE}`\n",
        "## Why\n\n讀者反映不夠用\n\n## What Changes\n\n- `example.FooTest#other`\n",
    ],
)
def test_record_without_reason_or_rule_does_not_count(project: Project, text: str) -> None:
    project.commit({SOURCE: "class Foo {}", TEST: source_of("UT-001 新"), PROPOSAL: text})
    assert project.problems(FAILED, PASSED) == {RULE: ["沒有留下修改原因"]}


def test_old_records_cannot_be_reused(project: Project) -> None:
    project.git("checkout", "-q", "base")
    project.commit({PROPOSAL: f"## Why\n\n舊原因\n\n- `{RULE}`\n"})
    project.git("checkout", "-q", "-B", "work")
    project.commit(
        {
            SOURCE: "class Foo {}",
            TEST: source_of("UT-001 新"),
            PROPOSAL: f"## Why\n\n舊原因加一句\n\n- `{RULE}`\n",
        }
    )
    assert project.problems(FAILED, PASSED) == {RULE: ["沒有留下修改原因"]}


def test_failures_from_before_the_change_are_ignored(project: Project) -> None:
    project.commit({SOURCE: "class Foo {}"})
    assert project.problems(FAILED, FAILED) == {}


def test_nothing_runs_when_the_program_did_not_change(project: Project) -> None:
    project.commit({"docs/rules.md": "x"})
    assert project.problems() == {}
    project.runs.assert_not_called()


def test_deleting_a_rule_needs_a_reason_but_renaming_does_not(project: Project) -> None:
    project.commit({TEST: source_of(method="rejectsAtLimit")})
    assert project.problems() == {}
    project.commit({TEST: source_of("UT-003 別的規則", "other")})
    assert project.problems() == {RULE: ["沒有留下修改原因"]}


def test_uncompilable_tests_need_one_reason_per_class(project: Project) -> None:
    project.commit({SOURCE: "class Foo {}"})
    result = ({}, [(ROOT_MODULE, "example.FooTest")])
    assert project.problems(result) == {"example.FooTest": ["沒有留下修改原因"]}
    project.commit({PROPOSAL: "## Why\n\n方法改名\n\n- `example.FooTest`\n"})
    assert project.problems(result) == {"example.FooTest": []}


def test_worktrees_are_removed(project: Project) -> None:
    project.commit({SOURCE: "class Foo {}"})
    project.problems(FAILED, PASSED)
    worktrees = project.root / ".git/worktrees"
    assert not worktrees.exists() or not list(worktrees.iterdir())


def maven(output: str = "") -> dict:
    return {"exit_code": 1, "timed_out": False, "maven_errors": output, "output": output}


def test_uncompilable_class_does_not_hide_the_others(project: Project) -> None:
    other = "src/test/java/example/BarTest.java"
    project.commit({other: source_of().replace("FooTest", "BarTest")})

    def run(worktree: Path, names: str, _java: object, _module: object) -> dict:
        if "FooTest" in names:
            return maven(f"[ERROR] /tmp/x/{TEST}:[3,5] cannot find symbol")
        reports = worktree / "target/surefire-reports"
        reports.mkdir(parents=True)
        (reports / "TEST-example.BarTest.xml").write_text(
            '<testsuite><testcase classname="example.BarTest" name="rejects">'
            '<failure message="x"/></testcase></testsuite>'
        )
        return maven()

    with patch.object(checker, "run_maven", side_effect=run):
        failed, broken = checker.run_module(
            project.root, ROOT_MODULE, ["example.FooTest", "example.BarTest"], None
        )
    assert broken == ["example.FooTest"]
    # allows 沒有出現在報告裡，不能當成通過。
    assert failed == {"example.BarTest": {"rejects", "allows"}}


def test_broken_program_is_an_error_instead_of_a_pass(project: Project) -> None:
    with (
        patch.object(checker, "run_maven", return_value=maven(f"[ERROR] /x/{SOURCE}:[1,1] bad")),
        pytest.raises(checker.RequestError, match="無法執行改動前的測試"),
    ):
        checker.run_module(project.root, ROOT_MODULE, ["example.FooTest"], None)


def test_modules_are_checked_separately(project: Project) -> None:
    project.git("checkout", "-q", "base")
    moved = "orders/src/test/java/example/OrderTest.java"
    project.commit({"orders/pom.xml": "<project/>", moved: source_of(), "pom.xml": "<project/>"})
    project.git("checkout", "-q", "-B", "work")
    assert list(checker.rules_in(project.root)) == [
        (ROOT_MODULE, "example.FooTest"),
        (PurePosixPath("orders"), "example.OrderTest"),
    ]
    project.git("rm", "-q", "orders/pom.xml")
    project.commit({SOURCE: "class Foo { int limit = 7; }"})
    with (
        patch.object(checker, "resolve_java"),
        patch.object(checker, "run_module", return_value=({}, [])) as runs,
    ):
        found = checker.find_changes(project.root, "base")
    # 模組被移除時，舊測試沒有程式可以執行，要為每個測試類別寫原因。
    assert [(item["rule"], item["kind"]) for item in found["rules"]] == [
        ("example.OrderTest", "not-compiled")
    ]
    assert runs.call_args.args[1:3] == (ROOT_MODULE, ["example.FooTest"])


@pytest.mark.parametrize(
    ("path", "ignored"),
    [
        ("src/test/java/example/FooTest.java", True),
        ("orders/src/test/java/example/OrderTest.java", True),
        ("openspec/specs/x/spec.md", True),
        ("src/main/java/example/docs/Foo.java", False),
        ("orders/pom.xml", False),
    ],
)
def test_only_files_without_behavior_are_ignored(path: str, ignored: bool) -> None:
    assert bool(checker.WITHOUT_BEHAVIOR.match(path)) is ignored


def checked(project: Project, after: str = "UT-001 已有 7 本時拒絕") -> dict:
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=project.root, capture_output=True, text=True, check=True
    ).stdout.strip()
    rule = {"rule": RULE, "kind": "changed", "before": OLD, "after": after, "problems": ["x"]}
    record = {"base": "b", "head": head, "rules": [rule]}
    write_record(checker.record_file(project.root), record)
    return rule


def draft(**changes: object) -> dict:
    return {"name": "raise-limit", "rules": [RULE], "reason": "看不出來", **changes}


def test_written_reason_satisfies_the_check(project: Project) -> None:
    checked(project)
    for answer, own, reason in ((ACCEPT, "", "看不出來"), (OWN_REASON, "讀者\n反映", "讀者 反映")):
        result = save_reason(project.root, draft(), answer, own)
        text = (project.root / result["location"]).read_text("utf-8")
        assert why(text) == reason
        assert "確認原因的人：Git 設定的名字 王小明（未驗證），" in text
        project.git("add", "--all")
        project.git("commit", "-qm", "reason")
        assert RULE in checker.explained_rules(project.root, "HEAD", [("A", result["location"])])
        checked(project)
    assert len(list((project.root / ARCHIVE).iterdir())) == 2


def test_unconfirmed_reason_is_never_written(project: Project) -> None:
    checked(project)
    assert save_reason(project.root, draft(), MISTAKE, "x")["status"] == "not-intended"
    assert save_reason(project.root, draft(), OWN_REASON, " ")["status"] == "own-answer-empty"
    assert not (project.root / ARCHIVE).exists()


def test_only_checked_rules_can_be_explained(project: Project) -> None:
    assert "find_rule_changes" in selected_rules(project.root, draft())[1][0]
    rule = checked(project)
    assert selected_rules(project.root, draft()) == ([rule], [])
    assert RULE + "x" in selected_rules(project.root, draft(rules=[RULE + "x"]))[1][0]
    checked(project, after=OLD)
    assert "標題" in selected_rules(project.root, draft())[1][0]
    checked(project)
    project.commit({SOURCE: "class Foo { int again; }"})
    assert "find_rule_changes" in selected_rules(project.root, draft())[1][0]


def test_form_fits_in_three_lines(project: Project) -> None:
    text = reason_text([checked(project)], "第一行\n第二行")
    assert len(text.splitlines()) == 3


@pytest.mark.parametrize(
    ("action", "status"), [("accept", "written"), ("decline", "stopped-by-engineer")]
)
def test_reason_comes_from_the_client_form(
    project: Project, monkeypatch: pytest.MonkeyPatch, action: str, status: str
) -> None:
    pytest.importorskip("mcp")
    import unit_test_mcp
    from mcp import Client
    from mcp.types import ElicitResult

    checked(project)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project.root))

    async def reply(_context, _params) -> ElicitResult:
        return ElicitResult(action=action, content={"answer": ACCEPT} if action == "accept" else None)

    async def call():
        async with Client(unit_test_mcp.server, elicitation_callback=reply) as client:
            return await client.call_tool("record_rule_change", {"change": draft()})

    result = asyncio.run(call())
    assert json.loads(result.content[0].text)["status"] == status
    assert (project.root / ARCHIVE).exists() is (status == "written")
