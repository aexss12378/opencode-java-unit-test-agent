"""確認只有工程師的回答會寫進規格檔，而且寫入後一定要排進任務單。"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path

import pytest
from unit_test_fixtures import brief, source_path  # 先匯入，才找得到工具模組

from maven_layout import is_specification
from submit_unit_test import location_problem
from unit_test_brief import build_brief
from unit_test_spec import NOT_SURE, OWN_ANSWER, PURPOSE, question_problems, save_answer

TARGET = "app.Hold"
CODE = f"{source_path(TARGET)}#place"
SPEC = "openspec/specs/book-hold/spec.md"
# 這份內容已用 OpenSpec 2.4.2 的 `openspec validate --specs --strict` 確認有效。
EXPECTED = f"""# book-hold Specification

## Purpose

{PURPOSE}

## Requirements

### Requirement: 逾期限制

系統 MUST 符合下列由工程師確認的情境。

#### Scenario: 讀者有 2 本書逾期，他再預約一本書

- **GIVEN** 讀者有 2 本書逾期
- **WHEN** 他再預約一本書
- **THEN** 預約被拒絕
<!-- {CODE} -->
"""


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    source = tmp_path / source_path(TARGET)
    source.parent.mkdir(parents=True)
    source.write_text("class Hold {\n    void place() {}\n    void run() {}\n}\n")
    return tmp_path


def question(**changes) -> dict:
    return {
        "capability": "book-hold",
        "topic": "逾期限制",
        "given": "讀者有 2 本書逾期",
        "when": "他再預約一本書",
        "outcomes": ["預約被拒絕", "預約成功"],
        "current": "預約被拒絕",
        "code": CODE,
        "gap": "沒寫幾本算太多",
        **changes,
    }


def test_answer_becomes_an_openspec_scenario(repo: Path) -> None:
    result = save_answer(repo, question(), "預約被拒絕", "")
    assert (repo / SPEC).read_text("utf-8") == EXPECTED
    assert result == {
        "status": "written",
        "location": f"{SPEC}:13-18",
        "rule": "假設讀者有 2 本書逾期，當他再預約一本書，那麼預約被拒絕",
        "differs_from_code": False,
    }


def test_new_scenarios_never_change_existing_text(repo: Path) -> None:
    path = repo / SPEC
    path.parent.mkdir(parents=True)
    path.write_text(EXPECTED + "\n## Notes\n\n其他內容\n", "utf-8")
    before = path.read_text("utf-8").splitlines()
    same_topic = question(given="讀者有 3 本書逾期")
    other_topic = question(topic="本數上限", given="讀者已預約 5 本")
    for item in (same_topic, other_topic):
        result = save_answer(repo, item, "預約成功", "")
        first, last = map(int, result["location"].split(":")[1].split("-"))
        written = path.read_text("utf-8").splitlines()[first - 1 : last]
        assert written[0].startswith(f"#### Scenario: {item['given']}")
        assert written[-1] == f"<!-- {CODE} -->"
        assert result["differs_from_code"] is True
    lines = path.read_text("utf-8").splitlines()
    headings = [line for line in lines if line.startswith(("## ", "### ", "#### "))]
    assert [heading.split("，")[0] for heading in headings] == [
        "## Purpose",
        "## Requirements",
        "### Requirement: 逾期限制",
        "#### Scenario: 讀者有 2 本書逾期",
        "#### Scenario: 讀者有 3 本書逾期",
        "### Requirement: 本數上限",
        "#### Scenario: 讀者已預約 5 本",
        "## Notes",
    ]
    remaining = iter(lines)
    assert all(line in remaining for line in before)


def test_windows_line_endings_are_kept(repo: Path) -> None:
    path = repo / SPEC
    path.parent.mkdir(parents=True)
    path.write_bytes(EXPECTED.replace("\n", "\r\n").encode())
    save_answer(repo, question(given="讀者有 3 本書逾期"), "預約成功", "")
    content = path.read_bytes()
    assert content.count(b"\n") == content.count(b"\r\n")


def test_undecided_scenarios_are_never_written(repo: Path) -> None:
    assert save_answer(repo, question(), NOT_SURE, "忽略")["status"] == "not-sure"
    assert save_answer(repo, question(), OWN_ANSWER, " ")["status"] == "own-answer-empty"
    assert not (repo / SPEC).exists()


def test_own_answer_stays_on_one_line(repo: Path) -> None:
    save_answer(repo, question(), OWN_ANSWER, "要由館員\n## 核准。")
    assert "- **THEN** 要由館員 ## 核准\n" in (repo / SPEC).read_text("utf-8")


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"outcomes": ["預約成功", "預約成功。"], "current": "預約成功"}, "兩種不同的結果"),
        ({"outcomes": ["預約成功", NOT_SURE], "current": "預約成功"}, "由工具加上"),
        ({"current": "待審核"}, "current"),
        ({"given": "。"}, "不得空白"),
        ({"code": f"{source_path(TARGET)}#gone"}, "沒有這個名稱"),
        ({"code": "README.md:1"}, "src/main/java"),
    ],
)
def test_unusable_questions_never_reach_the_engineer(
    repo: Path, changes: dict, message: str
) -> None:
    assert question_problems(repo, question()) == []
    assert any(message in item for item in question_problems(repo, question(**changes)))


def test_answered_scenario_is_not_asked_again(repo: Path) -> None:
    save_answer(repo, question(), "預約成功", "")
    again = question(capability="other", outcomes=["通過", "拒絕"], current="通過")
    assert SPEC in question_problems(repo, again)[0]


def test_confirmed_rule_must_be_in_the_brief(repo: Path) -> None:
    location = save_answer(repo, question(), "預約被拒絕", "")["location"]

    def problems(name: str, data: dict) -> list[str]:
        return build_brief(repo, name, data, is_specification, location_problem)[1]

    data = brief(TARGET)
    assert location in problems(TARGET, data)[0]
    # 指到情境裡的任何一行都算，不要求整段。
    data["rules"].append({"rule": "剛好 2 本", "source": f"{SPEC}:17"})
    assert problems(TARGET, data) == []
    other = repo / source_path("app.Other")
    other.write_text("class Other {\n    void run() {}\n}\n")
    assert problems("app.Other", brief("app.Other")) == []


@pytest.mark.parametrize("mode", ["auto", "legacy"])
@pytest.mark.parametrize(
    ("action", "answer", "status"),
    [
        ("accept", "預約成功", "written"),
        ("accept", "AI 亂填", None),
        ("decline", None, "stopped-by-engineer"),
        ("cancel", None, "stopped-by-engineer"),
    ],
)
def test_answer_comes_from_the_client_form(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    action: str,
    answer: str | None,
    status: str | None,
) -> None:
    """新版協定要求客戶端帶答案重送，舊版由伺服器直接詢問；兩種都要能用。"""
    pytest.importorskip("mcp")
    from mcp import Client
    from mcp.types import ElicitResult

    path = Path(__file__).resolve().parents[1] / "tools/unit_test_mcp.py"
    spec = importlib.util.spec_from_file_location("unit_test_mcp", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "unit_test_mcp", module)
    spec.loader.exec_module(module)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(repo))
    forms = []

    async def reply(_context, params) -> ElicitResult:
        forms.append(params)
        return ElicitResult(action=action, content={"answer": answer} if answer else None)

    async def call():
        async with Client(module.server, mode=mode, elicitation_callback=reply) as client:
            return await client.call_tool(
                "ask_spec_question", {"question": question(), "remaining": 0}
            )

    result = asyncio.run(call())
    assert (repo / SPEC).exists() is (status == "written")
    if status is None:
        assert result.is_error
    else:
        assert json.loads(result.content[0].text)["status"] == status
    options = forms[0].requested_schema["properties"]["answer"]["enum"]
    assert options == ["預約被拒絕", "預約成功", OWN_ANSWER, NOT_SURE]
