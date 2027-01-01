"""把工程師對具體情境的回答寫成 OpenSpec 規格。

問題由 AI 提出，但答案由 Claude Code 的表單直接交給工具，不經過 AI；寫進規格的文字也由
工具組成。所以沒有人回答的事，不會變成規格。claude.ai 的專案討論串沒有表單，答案只能由 AI
轉記（unit_test_cli.py），所以要附上本人訊息的編號供人核對。
"""

from __future__ import annotations

from pathlib import Path
from typing import TypedDict

from answered_by import account, answer_record
from check_decisions import comment_safe, marks_in, remove_mark
from maven_layout import is_source
from submit_unit_test import location_problem
from unit_test_brief import SCENARIO, SPEC_ROOT

PURPOSE = (
    "本檔記錄工程師逐一確認過的規則。問題由 /unit-test-spec 提出，答案由工程師決定，"
    "用來撰寫單元測試；和其他規格文件不同時，以本檔為準。"
)
# OpenSpec 要求每條 Requirement 都有一句含 MUST 的敘述；規則內容只寫在情境裡。
STATEMENT = "系統 MUST 符合下列由工程師確認的情境。"
OWN_ANSWER = "以上都不對，我自己寫"
NOT_SURE = "不確定，先不寫進規格"


class SpecQuestion(TypedDict):
    capability: str
    topic: str
    given: str
    when: str
    outcomes: list[str]
    current: str
    code: str
    gap: str
    # 這題要確認的推測：程式裡「推測：」後面的文字；沒有就是空字串。
    guess: str


class SpecResult(TypedDict, total=False):
    status: str
    location: str
    rule: str
    differs_from_code: bool
    guess: str


def clean(text: str) -> str:
    """壓成一行並去掉句尾標點。"""
    return " ".join(text.split()).strip("，。 ")


def scenario_name(question: SpecQuestion) -> str:
    return f"{clean(question['given'])}，{clean(question['when'])}"


def spec_path(question: SpecQuestion) -> str:
    return f"{SPEC_ROOT}{question['capability']}/spec.md"


def read_spec(path: Path) -> str:
    # 不轉換換行符號，避免整份檔案都變成差異。
    return path.read_bytes().decode("utf-8") if path.is_file() else ""


def choices(question: SpecQuestion) -> list[str]:
    return [*map(clean, question["outcomes"]), OWN_ANSWER, NOT_SURE]


def question_problems(repo: Path, question: SpecQuestion) -> list[str]:
    outcomes = [clean(outcome) for outcome in question["outcomes"]]
    problems = []
    if not (repo / spec_path(question)).resolve().is_relative_to(repo):
        problems.append("規格檔不在專案內")
    if not is_source(question["code"]):
        problems.append("code 必須是 src/main/java 的方法")
    elif problem := location_problem(repo, question["code"]):
        problems.append(problem)
    elif question["guess"]:
        # 找不到或不只一個時，不知道確認後要拿掉哪一個標記。
        found = marks_in(repo / question["code"].partition("#")[0]).count(question["guess"])
        if found != 1:
            problems.append(f"程式裡有 {found} 個內容相同的推測標記，guess 必須剛好對應一個")
    if account(repo) is None:
        problems.append("不知道回答的人是誰，請先登入 Git 平台的指令工具，或設定 git config user.name")
    texts = [question["topic"], question["given"], question["when"], *outcomes]
    if not all(map(clean, texts)):
        problems.append("主題、情境與結果不得空白")
    # 答案都一樣，問了也不會改變測試的預期結果。
    if len(outcomes) < 2 or len(set(outcomes)) != len(outcomes):
        problems.append("outcomes 至少要有兩種不同的結果，而且不得重複")
    if {OWN_ANSWER, NOT_SURE} & set(outcomes):
        problems.append("「自己寫」和「不確定」由工具加上，不要放進 outcomes")
    if clean(question["current"]) not in outcomes:
        problems.append("current 必須是 outcomes 其中一個")
    heading = f"{SCENARIO}{scenario_name(question)}"
    for path in sorted((repo / SPEC_ROOT).rglob("spec.md")):
        if heading in read_spec(path).splitlines():
            problems.append(f"規格已經有這個情境：{path.relative_to(repo).as_posix()}")
    return problems


def question_text(question: SpecQuestion, remaining: int) -> str:
    """Claude Code 的表單只直接顯示前三行，其餘會收起來，所以重點都要放在三行內。"""
    later = f"（之後約還有 {remaining} 題）" if remaining else "（最後一題）"
    path, _, method = question["code"].partition("#")
    guess = f"；寫程式時的推測：{clean(question['guess'])}" if question["guess"] else ""
    return "\n".join(
        [
            f"假設{clean(question['given'])}，當{clean(question['when'])}，結果應該是什麼？{later}",
            f"為什麼問：{clean(question['gap'])}{guess}",
            f"AI 讀到程式現在的結果：{clean(question['current'])}（{Path(path).stem}.{method}）",
        ]
    )


def section_end(lines: list[str], heading: str, stops: tuple[str, ...]) -> int:
    """回傳章節最後一行有內容的下一個位置。"""
    start = lines.index(heading) + 1
    end = next(
        (n for n in range(start, len(lines)) if lines[n].startswith(stops)), len(lines)
    )
    while not lines[end - 1].strip():
        end -= 1
    return end


def audit_lines(repo: Path, question: SpecQuestion, outcome: str, message: str) -> list[str]:
    """留下推測的內容、結果，以及誰在什麼時候回答；被否決的也留。"""
    lines = []
    current = clean(question["current"])
    if question["guess"]:
        verdict = "確認" if outcome == current else "否決"
        lines.append(f"<!-- {verdict}的推測：{comment_safe(question['guess'])} -->")
    if outcome != current:
        lines.append(f"<!-- 回答時程式的結果：{comment_safe(current)} -->")
    who = account(repo) or "不明"
    lines.append(f"<!-- 回答的人：{comment_safe(answer_record(repo, who))} -->")
    if message:
        lines.append(f"<!-- 回答來源：claude.ai 專案討論串的訊息 {message}，由 AI 轉記，工具沒有核對 -->")
    return lines


def add_scenario(repo: Path, question: SpecQuestion, outcome: str, message: str = "") -> str:
    """只新增情境，不改動原有內容；回傳寫入的位置。"""
    spec = spec_path(question)
    path = repo / spec
    text = read_spec(path)
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines() or [
        f"# {question['capability']} Specification", "", "## Purpose", "", PURPOSE,
    ]
    if "## Requirements" not in lines:
        lines += ["", "## Requirements"]
    requirement = f"### Requirement: {clean(question['topic'])}"
    if requirement not in lines:
        end = section_end(lines, "## Requirements", ("# ", "## "))
        lines[end:end] = ["", requirement, "", STATEMENT]
    block = [
        f"{SCENARIO}{scenario_name(question)}",
        "",
        f"- **GIVEN** {clean(question['given'])}",
        f"- **WHEN** {clean(question['when'])}",
        f"- **THEN** {outcome}",
        *audit_lines(repo, question, outcome, message),
        # 讓準備工具知道這條規則屬於哪支程式，沒排進任務單就不能派工。
        f"<!-- {question['code']} -->",
    ]
    start = section_end(lines, requirement, ("# ", "## ", "### ")) + 1
    lines[start - 1 : start - 1] = ["", *block]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((newline.join(lines) + newline).encode("utf-8"))
    return f"{spec}:{start + 1}-{start + len(block)}"


def save_answer(
    repo: Path, question: SpecQuestion, answer: str, own: str, message: str = ""
) -> SpecResult:
    """`message` 是專案討論串裡本人回答的訊息編號；用表單回答時沒有。"""
    if answer == NOT_SURE:
        return {"status": "not-sure"}
    outcome = clean(own if answer == OWN_ANSWER else answer)
    if not outcome:
        return {"status": "own-answer-empty"}
    result: SpecResult = {
        "status": "written",
        "location": add_scenario(repo, question, outcome, message),
        "rule": f"假設{clean(question['given'])}，當{clean(question['when'])}，那麼{outcome}",
        "differs_from_code": outcome != clean(question["current"]),
    }
    if question["guess"]:
        # 否決的推測還留在程式裡，要等程式改成正確的結果才能拿掉標記。
        if result["differs_from_code"]:
            result["guess"] = "rejected"
        else:
            remove_mark(repo / question["code"].partition("#")[0], question["guess"])
            result["guess"] = "confirmed"
    return result
