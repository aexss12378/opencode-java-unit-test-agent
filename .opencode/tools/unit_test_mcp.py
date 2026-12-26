# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "mcp==2.4.1",
#   "tree-sitter==0.26.1",
#   "tree-sitter-java==0.23.5",
# ]
# ///
"""把單元測試的排序、準備、驗證、提交與發布工具包成 MCP，供 OpenCode 以外的 harness 使用。"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Annotated, Any, Literal, cast

from mcp.server import MCPServer
from mcp.server.elicitation import AcceptedElicitation, ElicitationResult
from mcp.server.mcpserver import Elicit, Resolve
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field, create_model

from unit_test_spec import (
    SpecQuestion,
    choices,
    question_problems,
    question_text,
    save_answer,
)

TOOLS = Path(__file__).resolve().parent
# 後端收到 SIGTERM 後會先停掉 Maven 或 Git，再輸出結果；逾時才強制結束。
CANCEL_GRACE_SECONDS = 15

TargetClass = Annotated[
    str, Field(pattern=r"^[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+$")
]
Worktree = Annotated[
    str, Field(pattern=r"^unit-test-worktrees/[a-z0-9][a-z0-9-]*$")
]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


RuleId = Annotated[str, Field(pattern=r"^R-[0-9]{2,}$")]


class TestCase(Input):
    id: str = Field(pattern=r"^UT-[0-9]{3,}$")
    scenario: str = Field(
        min_length=1, max_length=4000, description="測試情境、輸入與前置條件"
    )
    expected: str = Field(
        min_length=1, max_length=4000, description="可觀察的預期結果"
    )
    evidence: str = Field(
        min_length=1,
        max_length=4000,
        description="外部規格位置，或以「目前實作：」標示的行為依據",
    )
    rule_ids: list[RuleId] = Field(
        default=[],
        max_length=3,
        description="這個案例驗證任務單的哪幾條規則；沒有任務單時省略",
    )


class RuleIssue(Input):
    rule_id: Annotated[str, Field(pattern=r"^[RC]-[0-9]{2,}$")]
    kind: Literal["incorrect", "cannot-test"] = Field(
        description="incorrect：規則與規格或程式不符；cannot-test：單元測試做不到"
    )
    reason: str = Field(
        min_length=10, max_length=200, description="具體理由，會列進 PR 給工程師決定"
    )


SurvivorId = Annotated[str, Field(pattern=r"^M-[0-9]{2,}$")]


class SurvivorExplanation(Input):
    id: SurvivorId = Field(description="最新一次驗證 mutation_survivors 的 id")
    kind: Literal["no-effect", "spec-conflict"] = Field(
        description="no-effect：改了對外行為也沒差；spec-conflict：規格互相矛盾或和程式衝突，無法決定預期結果"
    )
    reason: str = Field(
        min_length=10, max_length=200, description="具體理由，由協調代理查證後才算數"
    )


Location = Annotated[
    str,
    Field(
        pattern=r"^[^:#`\s][^:#`]*(:[0-9]+(-[0-9]+)?|#[A-Za-z_$][\w$]*)$",
        max_length=300,
        description="規格寫相對路徑加行號，例如 docs/rules.md:12 或 docs/rules.md:12-15；Java 程式寫相對路徑加方法名稱，例如 src/main/java/example/Foo.java#total",
    ),
]
ShortText = Annotated[str, Field(min_length=1, max_length=200)]
TestNames = Annotated[
    list[Annotated[str, Field(pattern=r"^[A-Za-z_$][\w$]*$")]],
    Field(min_length=1, max_length=50, description="對應的測試方法名稱，不含括號"),
]


class Decision(Input):
    summary: ShortText = Field(description="一句白話，說明要工程師決定什麼")
    locations: list[Location] = Field(min_length=1, max_length=4)


class SurvivorReview(Input):
    target_class: TargetClass
    id: SurvivorId
    verdict: Literal["no-effect", "spec-conflict", "rejected"] = Field(
        description="no-effect：改了對外行為也沒差；spec-conflict：規格互相矛盾或和程式衝突；rejected：其實測得到，或理由不成立"
    )
    reason: str = Field(
        min_length=10,
        max_length=200,
        description="你自己查證後的具體理由，會放在 PR 最上方；rejected 時寫要補什麼測試",
    )
    evidence: list[Location] = Field(
        min_length=1, max_length=4, description="你查證的位置"
    )


class Rule(Input):
    rule: ShortText = Field(description="用白話寫規格要求什麼")
    spec: Location
    tests: TestNames


class Assumption(Input):
    behavior: ShortText = Field(description="規格沒寫、照現有程式推測的行為")
    code: Location
    tests: TestNames


class Untested(Input):
    behavior: ShortText = Field(description="沒有測到的組合或行為")
    reason: ShortText


class SkippedTarget(Input):
    target_class: str = Field(min_length=1, max_length=300)
    reason: ShortText = Field(description="為什麼不需要單元測試")


class BriefRule(Input):
    rule: ShortText = Field(description="一條要測的規則，寫出門檻值與預期結果")
    source: Location
    pitfall: ShortText | None = Field(
        default=None, description="這條最容易漏的地方；沒有就省略"
    )
    combinations: list[TargetClass] = Field(
        default=[],
        max_length=4,
        description="要列完全部交叉組合的 enum 完整名稱，必須是受測方法直接接收的參數，可重複；沒有就省略",
    )


class Brief(Input):
    specs: list[Annotated[str, Field(min_length=1, max_length=300)]] = Field(
        max_length=10, description="適用的規格檔相對路徑；沒有就傳空陣列"
    )
    rules: list[BriefRule] = Field(min_length=1, max_length=40)
    unclear: list[ShortText] = Field(
        max_length=10, description="規格沒寫清楚或互相矛盾的事；沒有就傳空陣列"
    )


class WorkspaceTarget(Input):
    target_class: TargetClass
    brief: Brief


class Question(Input):
    capability: str = Field(
        pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$",
        max_length=60,
        description="功能的英文代號，例如 book-hold；答案寫進 openspec/specs/<代號>/spec.md，已有的功能沿用原代號",
    )
    topic: ShortText = Field(description="這條規則的主題，不要透露答案，例如：逾期限制")
    given: ShortText = Field(description="前提，寫出實際數值，例如：讀者有 2 本書逾期")
    when: ShortText = Field(description="動作，例如：他再預約一本書")
    outcomes: list[ShortText] = Field(
        min_length=2,
        description="可能的結果，要能直接當成測試的預期結果，例如：預約成功",
    )
    current: ShortText = Field(description="程式現在的結果，必須是 outcomes 其中一個")
    code: Location
    gap: ShortText = Field(
        description="規格現在怎麼寫、缺了什麼，例如：只寫「逾期太多不能預約」，沒寫幾本算太多"
    )


class SpecAnswer(BaseModel):
    answer: str
    own: str = Field(default="", title="自己寫的結果（選「我自己寫」才需要填）")


def project_root() -> Path:
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or TOOLS.parents[1]).resolve()


async def run_backend(script: str, payload: dict[str, Any]) -> str:
    root = project_root()
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(TOOLS / script),
        "--repo",
        str(root),
        cwd=root,
        env={
            **os.environ,
            "CI": "true",
            "TERM": "dumb",
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    communication = asyncio.ensure_future(
        process.communicate(json.dumps(payload).encode())
    )
    try:
        stdout, stderr = await asyncio.shield(communication)
    except asyncio.CancelledError:
        if process.returncode is None:
            process.terminate()
        # 等待期間框架可能再次取消，所以收尾放在獨立的 task。
        cleanup = asyncio.ensure_future(stop_backend(process, communication))
        _CLEANUPS.add(cleanup)
        cleanup.add_done_callback(_CLEANUPS.discard)
        raise
    try:
        return json.dumps(json.loads(stdout), ensure_ascii=False)
    except ValueError:
        return json.dumps(
            {
                "status": "tool-error",
                "message": f"{script} 沒有回傳有效 JSON",
                "exit_code": process.returncode,
                "stderr": stderr.decode("utf-8", "replace").strip()[-4000:],
            },
            ensure_ascii=False,
        )


_CLEANUPS: set[asyncio.Future[None]] = set()


async def stop_backend(
    process: asyncio.subprocess.Process, communication: asyncio.Future[Any]
) -> None:
    try:
        await asyncio.wait_for(communication, CANCEL_GRACE_SECONDS)
    except asyncio.TimeoutError:
        if process.returncode is None:
            process.kill()


server = MCPServer("unit-test")


@server.tool(structured_output=False)
async def rank_unit_test_targets(
    scope: Annotated[
        list[Annotated[str, Field(min_length=1)]] | None,
        Field(
            max_length=50,
            description="只處理這些類別或套件；可用簡單名稱或完整名稱。省略代表整個專案",
        ),
    ] = None,
    changed_since: Annotated[
        str | None,
        Field(description="只處理從這個 Git 分支、標籤或提交之後改過的類別"),
    ] = None,
) -> str:
    """盤點正式 Java 型別：列出還沒決定要不要測的候選與程式算的參考分數，以及先前計畫的進度；不呼叫模型、不修改專案。"""
    return await run_backend(
        "rank_unit_test_targets.py",
        {"scope": scope, "changed_since": changed_since},
    )


@server.tool(structured_output=False)
async def plan_unit_tests(
    targets: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=300)]],
        Field(max_length=200, description="要測的型別，依執行順序排列"),
    ],
    skipped: Annotated[
        list[SkippedTarget],
        Field(max_length=200, description="不需要測的型別與理由"),
    ],
) -> str:
    """保存測試計畫：盤點列出的每個候選都必須決定要測或略過，漏掉任何一個就不接受。"""
    return await run_backend(
        "plan_unit_tests.py",
        {"targets": targets, "skipped": [item.model_dump() for item in skipped]},
    )


@server.tool(structured_output=False)
async def prepare_unit_test_workspaces(
    targets: Annotated[list[WorkspaceTarget], Field(min_length=1, max_length=10)],
) -> str:
    """為計畫中的一批目標各建立一個 detached Git worktree，並存入任務單；不建立分支、不驗證或發布測試。"""
    return await run_backend(
        "prepare_unit_test_workspaces.py",
        {"targets": [target.model_dump() for target in targets]},
    )


@server.tool(structured_output=False)
async def read_unit_test_brief(
    target_class: TargetClass,
    worktree: Worktree,
    batch: Annotated[int, Field(ge=1, description="第幾批，從 1 開始")],
) -> str:
    """讀取任務單的一批規則；batches 是總批數，全部讀完才算看完任務單。"""
    return await run_backend(
        "read_unit_test_brief.py",
        {"target_class": target_class, "worktree": worktree, "batch": batch},
    )


@server.tool(structured_output=False)
async def read_unit_test_context(
    target_class: TargetClass,
    worktree: Worktree,
    omitted: Annotated[
        str,
        Field(
            max_length=500,
            description="選填。要補讀的內容：`類別全名#方法名稱` 或 `類別全名`",
        ),
    ] = "",
) -> str:
    """讀取受測類別全文，以及相依類別中寫測試會用到的部分；加上 omitted 可補讀被省略的內容。"""
    result = await run_backend(
        "read_unit_test_context.py",
        {"target_class": target_class, "worktree": worktree, "omitted": omitted},
    )
    return str(json.loads(result).get("context", result))


@server.tool(structured_output=False)
async def validate_unit_test(
    target_class: TargetClass,
    worktree: Worktree,
    test_cases: Annotated[list[TestCase], Field(min_length=1, max_length=100)],
    rule_issues: Annotated[
        list[RuleIssue],
        Field(max_length=100, description="沒有測試的規則與理由；不得用來略過能測的規則"),
    ] = [],  # noqa: B006 - 只會轉成 JSON，不會被改動
) -> str:
    """在 prepare 建立的 detached worktree 中驗證單一 Java 型別測試檔，核對 Maven、Surefire 與 JaCoCo。"""
    return await run_backend(
        "validate_unit_test.py",
        {
            "target_class": target_class,
            "worktree": worktree,
            "test_cases": [case.model_dump() for case in test_cases],
            "rule_issues": [issue.model_dump() for issue in rule_issues],
        },
    )


@server.tool(structured_output=False)
async def submit_unit_test(
    target_class: TargetClass,
    worktree: Worktree,
    outcome: Annotated[
        Literal["passed", "blocked"],
        Field(description="驗證通過填 passed；停止而沒有通過填 blocked"),
    ],
    decisions: Annotated[list[Decision], Field(max_length=5)],
    rules: Annotated[list[Rule], Field(max_length=30)],
    assumptions: Annotated[list[Assumption], Field(max_length=30)],
    untested: Annotated[list[Untested], Field(max_length=30)],
    blocked_reason: Annotated[
        ShortText | None, Field(description="outcome 為 blocked 時必填：停止的原因")
    ] = None,
    survivors: Annotated[
        list[SurvivorExplanation],
        Field(max_length=100, description="突變測試沒抓到而且確定測不到的改法，逐項說明"),
    ] = [],  # noqa: B006 - 只會轉成 JSON，不會被改動
) -> str:
    """交出單一型別的結果：通過驗證的測試存成一個 commit，並記錄給工程師看的說明；不推送、不建立 PR。"""
    return await run_backend(
        "submit_unit_test.py",
        {
            "target_class": target_class,
            "worktree": worktree,
            "outcome": outcome,
            "decisions": [item.model_dump() for item in decisions],
            "rules": [item.model_dump() for item in rules],
            "assumptions": [item.model_dump() for item in assumptions],
            "untested": [item.model_dump() for item in untested],
            "blocked_reason": blocked_reason,
            "survivors": [item.model_dump() for item in survivors],
        },
    )


@server.tool(structured_output=False)
async def review_unit_test_survivors(
    run_id: Annotated[str, Field(pattern=r"^[0-9a-f]{8}$")],
    reviews: Annotated[list[SurvivorReview], Field(max_length=200)],
) -> str:
    """逐項判斷突變測試沒抓到的改法。reviews 傳空陣列時只列出待判斷的項目；全部判斷完才能發布。"""
    return await run_backend(
        "review_unit_test_survivors.py",
        {"run_id": run_id, "reviews": [item.model_dump() for item in reviews]},
    )


@server.tool(structured_output=False)
async def publish_unit_test(
    run_id: Annotated[str, Field(pattern=r"^[0-9a-f]{8}$")],
) -> str:
    """全部子代理結束後呼叫一次：把通過驗證的提交依功能合併，整組重跑測試，再各建立一個 Draft PR；不會轉為 Ready 或合併。"""
    return await run_backend("publish_unit_test.py", {"run_id": run_id})


def ask_engineer(question: Question, remaining: int) -> Elicit[SpecAnswer]:
    item = cast(SpecQuestion, question.model_dump())
    if problems := question_problems(project_root(), item):
        raise ToolError(f"題目有誤，還沒有問工程師：{'；'.join(problems)}")
    # 表單只接受列出的選項，其他回答一律視為無效。
    options: Any = Literal[tuple(choices(item))]
    form = create_model(
        "SpecAnswerForm",
        __base__=SpecAnswer,
        answer=(options, Field(title="結果")),
    )
    return Elicit(question_text(item, remaining), form)


@server.tool(structured_output=False)
async def ask_spec_question(
    question: Question,
    remaining: Annotated[int, Field(ge=0, description="這題之後還打算問幾題")],
    reply: Annotated[ElicitationResult[SpecAnswer], Resolve(ask_engineer)],
) -> str:
    """請工程師決定一個規格沒寫清楚的情境，並把回答直接寫進 OpenSpec 規格檔。只能問，不能代答；沒有回答就不會寫入。"""
    if not isinstance(reply, AcceptedElicitation):
        return json.dumps({"status": "stopped-by-engineer"})
    item = cast(SpecQuestion, question.model_dump())
    result = save_answer(project_root(), item, reply.data.answer, reply.data.own)
    return json.dumps(result, ensure_ascii=False)


if __name__ == "__main__":
    server.run("stdio")
