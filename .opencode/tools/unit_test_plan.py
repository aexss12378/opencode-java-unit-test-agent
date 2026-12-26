"""保存協調代理決定的測試計畫，讓分批進行與中斷後繼續都有依據。

盤點工具寫入清單（inventory），協調代理的決定寫入計畫（plan），兩者都放在主專案的
Git 目錄，不會弄髒工作目錄。型別原始碼改過後，舊決定自動失效，要重新決定。
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any, NamedTuple

from unit_test_worktree import (
    WorktreeError,
    git_directory,
    read_record,
    resolve_worktree,
    run_file,
    submission_file,
    write_record,
)

INVENTORY_NAME = "opencode-unit-test-inventory.json"
PLAN_NAME = "opencode-unit-test-plan.json"
REPORT_NAME = "opencode-unit-test-plan.md"
MAXIMUM_STARTS = 2
PREVIEW = 20

# 依報告的顯示順序；值同時是 PR 說明使用的固定用語。
PENDING = "排在後面的批次"
DONE = "已寫好測試"
BLOCKED = "先前停止，沒有完成"
SKIPPED = "AI 判斷不需要測試"
UNDECIDED = "還沒決定要不要測"
TESTED = "已有同名測試"
ON_BRANCH = "測試已在未合併的分支"
EXCLUDED = "程式排除"


class PlanError(RuntimeError):
    """可安全回傳給代理的計畫錯誤。"""


class State(NamedTuple):
    status: str
    detail: str = ""


def shared_file(repo: Path, name: str) -> Path:
    return git_directory(repo, "--git-common-dir") / name


def read_inventory(repo: Path, head: str) -> dict[str, Any]:
    inventory = read_record(shared_file(repo, INVENTORY_NAME))
    if inventory is None:
        raise PlanError("還沒有盤點結果，請先呼叫 rank_unit_test_targets")
    if inventory["head"] != head:
        raise PlanError("盤點後專案又有新的提交，請重新呼叫 rank_unit_test_targets")
    return inventory


def write_inventory(repo: Path, inventory: dict[str, Any]) -> None:
    write_record(shared_file(repo, INVENTORY_NAME), inventory)


def read_plan(repo: Path) -> dict[str, dict[str, Any]]:
    return read_record(shared_file(repo, PLAN_NAME)) or {}


def write_plan(repo: Path, plan: dict[str, dict[str, Any]]) -> None:
    write_record(shared_file(repo, PLAN_NAME), plan)


def progress(repo: Path, name: str, entry: dict[str, Any], covered: bool) -> State:
    """依實際的提交與發布紀錄判斷進度，不採用模型的說法。"""
    if not entry["starts"]:
        return State(PENDING)
    run = read_record(run_file(repo, entry["run_id"])) or {}
    if any(name in item["classes"] for item in run.get("pull_requests", [])):
        return State(DONE)
    try:
        submission = read_record(
            submission_file(resolve_worktree(repo, entry["worktree"]))
        )
    except WorktreeError:
        # 工程師已清掉工作樹；測試有留下來就算完成。
        if covered:
            return State(DONE)
        submission = None
    if submission is None:
        if entry["starts"] >= MAXIMUM_STARTS:
            return State(BLOCKED, f"派出 {entry['starts']} 次都沒有回報結果")
        return State(PENDING)
    if submission["outcome"] == "blocked":
        return State(BLOCKED, submission["blocked_reason"])
    if run.get("finished"):
        return State(BLOCKED, "測試通過，但沒有收進 PR")
    return State(DONE)


def classify(
    repo: Path, inventory: dict[str, Any], plan: dict[str, dict[str, Any]]
) -> dict[str, State]:
    """算出範圍內每個型別目前的狀態，確保沒有型別默默消失。"""
    states = {}
    for name, item in inventory["types"].items():
        if not item["in_scope"]:
            continue
        covered = (
            State(TESTED)
            if item["has_test"]
            else State(ON_BRANCH, item["test_branch"])
            if item["test_branch"]
            else None
        )
        entry = plan.get(name)
        if entry and entry["source_sha256"] == item["source_sha256"]:
            if entry["action"] == "skip":
                states[name] = State(SKIPPED, entry["reason"])
                continue
            state = progress(repo, name, entry, covered is not None)
            if state.status == PENDING and covered and not entry["redo"]:
                state = covered
            states[name] = state
        elif item["requested"]:
            states[name] = State(UNDECIDED)
        elif item["excluded"]:
            states[name] = State(EXCLUDED, item["excluded"])
        elif covered and not item["redo"]:
            states[name] = covered
        else:
            states[name] = State(UNDECIDED)
    return states


def pending(states: dict[str, State], plan: dict[str, dict[str, Any]]) -> list[str]:
    names = [name for name, state in states.items() if state.status == PENDING]
    return sorted(names, key=lambda name: plan[name]["order"])


def preview(names: list[str]) -> dict[str, Any]:
    return {"count": len(names), "next": names[:PREVIEW]}


def skipped_reasons(states: dict[str, State], batch: list[str]) -> dict[str, int]:
    """給 PR 說明用的統計；理由是固定用語，細節只留在報告。"""
    return dict(
        Counter(
            state.detail if state.status == EXCLUDED else state.status
            for name, state in states.items()
            if name not in batch and state.status != DONE
        ).most_common()
    )


def unpublished_runs(repo: Path) -> list[str]:
    """找出已有測試通過、但還沒走完發布就中斷的批次。"""
    result = []
    for path in sorted(run_file(repo, "x").parent.glob("*.json")):
        run = read_record(path)
        # 舊版紀錄沒有這個欄位，無法判斷，不主動補發。
        if run.get("finished") is not False:
            continue
        published = {name for item in run["pull_requests"] for name in item["classes"]}
        for item in run["worktrees"]:
            try:
                submission = read_record(
                    submission_file(resolve_worktree(repo, item["worktree"]))
                )
            except WorktreeError:
                continue
            if (
                item["target_class"] not in published
                and submission
                and submission["outcome"] == "passed"
            ):
                result.append(path.stem)
                break
    return result


def write_report(
    repo: Path,
    inventory: dict[str, Any],
    plan: dict[str, dict[str, Any]],
    states: dict[str, State],
) -> str:
    order = pending(states, plan)
    lines = ["# 單元測試計畫", ""]
    for status in (
        PENDING,
        DONE,
        BLOCKED,
        SKIPPED,
        UNDECIDED,
        TESTED,
        ON_BRANCH,
        EXCLUDED,
    ):
        names = (
            order
            if status == PENDING
            else [name for name, state in states.items() if state.status == status]
        )
        lines += [f"## {status}（{len(names)}）", ""]
        for name in names:
            detail = states[name].detail or inventory["types"][name]["signals"]
            lines.append(f"- `{name}`" + (f"：{detail}" if detail else ""))
        lines.append("")
    path = shared_file(repo, REPORT_NAME)
    path.write_text("\n".join(lines), encoding="utf-8")
    return str(path)
