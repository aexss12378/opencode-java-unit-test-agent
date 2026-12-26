"""讓協調代理逐項判斷突變測試沒抓到的改法；沒有判斷完，發布工具不會開 PR。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from submit_unit_test import git, is_specification, location_problem, resolve_location
from unit_test_records import PassedSubmission
from unit_test_survivors import (
    NO_EFFECT,
    REJECTED,
    SPEC_CONFLICT,
    read_verdicts,
    reviewed,
    write_review,
)
from unit_test_worktree import (
    WorktreeError,
    read_run,
    read_submission,
    resolve_worktree,
    run_file,
)
from validate_unit_test import RequestError, install_signal_handlers

CONTEXT_LINES = 3
SOURCE_ROOT = "src/main/java"


def submissions(repo: Path, run_id: str) -> dict[str, tuple[Path, PassedSubmission]]:
    """這一批裡通過提交、還沒進 PR，而且有改法沒抓到的類別。"""
    run = read_run(run_file(repo, run_id))
    if run is None:
        raise RequestError(f"找不到 run_id：{run_id}")
    published = {name for item in run["pull_requests"] for name in item["classes"]}
    found: dict[str, tuple[Path, PassedSubmission]] = {}
    for item in run["worktrees"]:
        if item["target_class"] in published:
            continue
        try:
            worktree = resolve_worktree(repo, item["worktree"])
        except WorktreeError:
            # 工作樹已被清掉的類別由發布工具說明原因。
            continue
        submission = read_submission(worktree)
        if submission and submission["outcome"] == "passed" and submission["survivors"]:
            found[item["target_class"]] = (worktree, submission)
    return found


def source_lines(worktree: Path, commit: str, target_class: str, line: int) -> list[str]:
    path = f"{SOURCE_ROOT}/{target_class.replace('.', '/')}.java"
    lines = git(worktree, "show", f"{commit}:{path}").splitlines()
    first = max(1, line - CONTEXT_LINES)
    return [
        f"{number}: {text}"
        for number, text in enumerate(lines[first - 1 : line + CONTEXT_LINES], start=first)
    ]


def evidence_problems(worktree: Path, review: dict[str, Any]) -> list[str]:
    evidence = review["evidence"]
    problems = [
        problem for place in evidence if (problem := location_problem(worktree, place))
    ]
    if review["verdict"] == NO_EFFECT and not any(
        place.startswith(f"{SOURCE_ROOT}/") for place in evidence
    ):
        problems.append("no-effect 的 evidence 必須指出讓改法沒有差別的程式，例如呼叫端或被呼叫的方法")
    if review["verdict"] == SPEC_CONFLICT and not any(map(is_specification, evidence)):
        problems.append("spec-conflict 的 evidence 必須包含規格位置")
    return problems


def review(repo: Path, run_id: str, reviews: list[dict[str, Any]]) -> dict[str, Any]:
    found = submissions(repo, run_id)
    problems: list[str] = []
    seen: set[tuple[str, str]] = set()
    for item in reviews:
        key = (item["target_class"], item["id"])
        name = f"{item['target_class']} {item['id']}"
        worktree, submission = found.get(item["target_class"], (None, None))
        if worktree is None or submission is None or item["id"] not in {s["id"] for s in submission["survivors"]}:
            problems.append(f"{name}：沒有這個待確認的項目")
        elif key in seen:
            problems.append(f"{name}：同一個項目只能判斷一次")
        else:
            problems += [f"{name}：{problem}" for problem in evidence_problems(worktree, item)]
        seen.add(key)
    if problems:
        return {
            "status": "invalid-review",
            "message": "判斷內容有誤，這次全部沒有記錄；請修正後重新呼叫。",
            "problems": problems,
        }

    for target_class, (worktree, submission) in found.items():
        mine = [item for item in reviews if item["target_class"] == target_class]
        if not mine:
            continue
        verdicts = read_verdicts(worktree, submission["test_sha256"])
        for item in mine:
            verdicts[item["id"]] = {
                "verdict": item["verdict"],
                "reason": item["reason"],
                "evidence": [resolve_location(worktree, place) for place in item["evidence"]],
            }
        write_review(
            worktree,
            {"test_sha256": submission["test_sha256"], "verdicts": verdicts},
        )

    pending, rejected = [], []
    for target_class, (worktree, submission) in found.items():
        survivors = reviewed(worktree, submission)
        pending += [
            {
                "target_class": target_class,
                "id": item["id"],
                "original": item["original"],
                "mutated": item["mutated"],
                "claim": item["claim"],
                "claim_reason": item["claim_reason"],
                "source": source_lines(
                    worktree, submission["commit_sha"], target_class, item["line"]
                ),
            }
            for item in survivors
            if "verdict" not in item
        ]
        if any(item.get("verdict") == REJECTED for item in survivors):
            rejected.append(
                {
                    "target_class": target_class,
                    "worktree": worktree.relative_to(repo).as_posix(),
                }
            )
    return {
        "status": "review-required" if pending else "review-complete",
        "pending": pending,
        # 這些類別要重新派給子代理補測試。
        "rejected": rejected,
    }


def main() -> int:
    install_signal_handlers()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    args = parser.parse_args()
    try:
        data = json.load(sys.stdin)
        result = review(Path(args.repo).resolve(), data["run_id"], data["reviews"])
    except (RequestError, WorktreeError, OSError, UnicodeError) as exc:
        result = {"status": "review-failed", "message": str(exc)}
    except Exception as exc:  # noqa: BLE001 - CLI 邊界必須回傳有效 JSON
        result = {"status": "internal-error", "message": str(exc)}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] in ("review-required", "review-complete") else 3


if __name__ == "__main__":
    raise SystemExit(main())
