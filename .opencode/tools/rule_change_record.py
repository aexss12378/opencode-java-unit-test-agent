"""把工程師確認過的修改原因存成 OpenSpec 變更紀錄。

AI 只能起草；採用草稿、自己寫，或這不是故意改的，都由 Claude Code 的表單直接交給工具。
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import TypedDict, cast

from answered_by import account, answer_record
from check_rule_changes import ChangedRule, RuleChanges, record_file
from submit_unit_test import git
from unit_test_worktree import read_record

ARCHIVE = "openspec/changes/archive"
ACCEPT = "原因正確"
OWN_REASON = "原因不對，我自己寫"
MISTAKE = "這不是故意改的"
CHOICES = [ACCEPT, OWN_REASON, MISTAKE]


class ReasonDraft(TypedDict):
    name: str
    rules: list[str]
    reason: str


def one_line(text: str) -> str:
    return " ".join(text.split())


def selected_rules(repo: Path, draft: ReasonDraft) -> tuple[list[ChangedRule], list[str]]:
    """只接受檢查工具列出的規則，避免 AI 自己編。"""
    checked = cast(RuleChanges | None, read_record(record_file(repo)))
    if checked is None or checked["head"] != git(repo, "rev-parse", "HEAD"):
        return [], ["程式在檢查後又改過，請先重新呼叫 find_rule_changes"]
    known = {item["rule"]: item for item in checked["rules"]}
    problems = [f"檢查結果沒有這條規則：{rule}" for rule in draft["rules"] if rule not in known]
    rules = [known[rule] for rule in dict.fromkeys(draft["rules"]) if rule in known]
    problems += [
        f"{item['rule']} 的測試標題還是舊的規則，要先更新標題並提交"
        for item in rules
        if item["kind"] == "changed" and item["after"] == item["before"]
    ]
    if account(repo) is None:
        problems.append("不知道回答的人是誰，請先登入 Git 平台的指令工具，或設定 git config user.name")
    if not one_line(draft["reason"]):
        problems.append("reason 不得空白")
    return rules, problems


def change_line(item: ChangedRule) -> str:
    if item["kind"] == "not-compiled":
        return f"{item['before']}（{item['rule'].rsplit('.', 1)[-1]}）"
    return f"「{item['before']}」改成「{item['after'] or '不再測試'}」"


def reason_text(rules: list[ChangedRule], reason: str) -> str:
    """Claude Code 的表單只直接顯示前三行，重點都要放在三行內。"""
    return "\n".join(
        [
            f"這次改動讓 {len(rules)} 條規則變了，原因是什麼？",
            f"改了什麼：{'；'.join(map(change_line, rules))}",
            f"AI 猜的原因：{one_line(reason)}",
        ]
    )


def write_reason(repo: Path, name: str, rules: list[ChangedRule], reason: str) -> str:
    """每次改動一個新檔，不修改舊紀錄；回傳檔案位置。"""
    stem = f"{ARCHIVE}/{date.today().isoformat()}-{name}"
    folder = stem
    number = 2
    while (repo / folder).exists():
        folder = f"{stem}-{number}"
        number += 1
    lines = [f"# {name}", "", "## Why", "", one_line(reason), "", "## What Changes", ""]
    for item in rules:
        lines.append(f"- {change_line(item)}")
        lines.append(f"  測試：`{item['rule']}`")
    lines += ["", f"確認原因的人：{answer_record(repo, account(repo) or '不明')}"]
    path = repo / folder / "proposal.md"
    path.parent.mkdir(parents=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path.relative_to(repo).as_posix()


def save_reason(repo: Path, draft: ReasonDraft, answer: str, own: str) -> dict[str, str]:
    if answer == MISTAKE:
        return {"status": "not-intended"}
    reason = one_line(own if answer == OWN_REASON else draft["reason"])
    if not reason:
        return {"status": "own-answer-empty"}
    rules, _ = selected_rules(repo, draft)
    return {"status": "written", "location": write_reason(repo, draft["name"], rules, reason)}
