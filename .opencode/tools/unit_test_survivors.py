"""突變測試沒抓到的改法：逐項說明、協調代理的確認，以及留給 CI 核對的紀錄。

不看剩下幾個，只看每一個有沒有理由。寫測試的子代理只能提出說明，不能放行自己；
確認紀錄由協調代理專用的工具寫進工作樹的 Git 目錄，並對應到同一份測試內容。
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, cast

from unit_test_records import (
    ExplainedSurvivor,
    PassedSubmission,
    ReviewedSurvivor,
    Survivor,
    SurvivorReview,
    Verdict,
)
from unit_test_worktree import git_directory, read_record, write_record

NO_EFFECT = "no-effect"
SPEC_CONFLICT = "spec-conflict"
REJECTED = "rejected"
REVIEW_NAME = "opencode-unit-test-survivor-review.json"
COMMIT_KEY = "Unit-Test-Survivor: "
# 用來認出同一個改法；只有正式原始碼改過才會不同。
IDENTITY = ("line", "operator", "original", "mutated")


def review_file(worktree: Path) -> Path:
    return git_directory(worktree) / REVIEW_NAME


def write_review(worktree: Path, record: SurvivorReview) -> None:
    write_record(review_file(worktree), record)


def read_verdicts(worktree: Path, test_sha256: str) -> dict[str, Verdict]:
    """只採用針對同一份測試內容的確認；測試改過就要重新確認。"""
    record = cast(SurvivorReview | None, read_record(review_file(worktree)))
    if record is None or record["test_sha256"] != test_sha256:
        return {}
    return record["verdicts"]


def label(survivor: Survivor) -> str:
    return f"{survivor['id']} 第 {survivor['line']} 行 {survivor['original']} → {survivor['mutated']}"


def explanation_problems(
    survivors: Sequence[Survivor], explanations: Iterable[Mapping[str, Any]]
) -> list[str]:
    """最新一次驗證沒抓到的改法，每一項都要恰好有一個說明。"""
    counts = Counter(item["id"] for item in explanations)
    known = {survivor["id"] for survivor in survivors}
    problems = [
        f"沒抓到的改法還沒有說明：{label(survivor)}"
        for survivor in survivors
        if survivor["id"] not in counts
    ]
    problems += [f"最新一次驗證沒有這個編號：{name}" for name in sorted(set(counts) - known)]
    problems += [
        f"同一個編號只能說明一次：{name}"
        for name in sorted(known)
        if counts[name] > 1
    ]
    return problems


def explained(
    survivors: list[Survivor], explanations: Iterable[Mapping[str, Any]]
) -> list[ExplainedSurvivor]:
    by_id = {item["id"]: item for item in explanations}
    return [
        {**survivor, "claim": by_id[survivor["id"]]["kind"], "claim_reason": by_id[survivor["id"]]["reason"]}
        for survivor in survivors
    ]


def reviewed(worktree: Path, submission: PassedSubmission) -> list[ReviewedSurvivor]:
    """合併子代理的說明與協調代理的判斷；還沒判斷的項目沒有 `verdict`。"""
    survivors = submission["survivors"]
    if not survivors:
        return []
    verdicts = read_verdicts(worktree, submission["test_sha256"])
    return [
        cast(ReviewedSurvivor, {**survivor, **verdicts.get(survivor["id"], {})})
        for survivor in survivors
    ]


def commit_lines(survivors: list[ReviewedSurvivor]) -> list[str]:
    """寫進 commit 訊息：CI 看不到本機紀錄，靠這些內容分辨哪些已經確認過。"""
    return [
        COMMIT_KEY
        + json.dumps(
            {**dict(zip(IDENTITY, identity(survivor), strict=True)), "verdict": survivor["verdict"]},
            ensure_ascii=False,
        )
        for survivor in survivors
    ]


def identity(survivor: Mapping[str, Any]) -> tuple[Any, ...]:
    return tuple(survivor.get(key) for key in IDENTITY)


def confirmed_in_commits(messages: str) -> Counter[tuple[Any, ...]]:
    confirmed: Counter[tuple[Any, ...]] = Counter()
    for line in messages.splitlines():
        if not line.startswith(COMMIT_KEY):
            continue
        try:
            survivor = json.loads(line.removeprefix(COMMIT_KEY))
            if survivor["verdict"] in (NO_EFFECT, SPEC_CONFLICT):
                confirmed[identity(survivor)] += 1
        except (ValueError, TypeError, KeyError, AttributeError):
            # 看不懂的內容當成沒有確認過。
            continue
    return confirmed


def split_confirmed(
    survivors: list[Survivor], messages: str
) -> tuple[list[Survivor], list[Survivor]]:
    """分成 commit 裡確認過的，以及沒有確認過的。"""
    remaining = confirmed_in_commits(messages)
    confirmed, unconfirmed = [], []
    for survivor in survivors:
        key = identity(survivor)
        if remaining[key]:
            remaining[key] -= 1
            confirmed.append(survivor)
        else:
            unconfirmed.append(survivor)
    return confirmed, unconfirmed
