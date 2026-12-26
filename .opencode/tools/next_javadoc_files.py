# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "tree-sitter==0.26.1",
#   "tree-sitter-java==0.23.5",
# ]
# ///

"""取出下一批還沒有結果的檔案並記錄派工次數；全部有結果時回報完成。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from submit_javadoc import save_outcome
from validate_javadocs import (
    ValidationError,
    load_outcomes,
    load_state,
    save_state,
)

# Claude Code 預設最多同時執行 10 個工具，一批超過這個數量也只會排隊。
BATCH_SIZE = 10
# 和 /unit-test 相同：第一次沒有回報時重派一次，再沒有就列為未完成。
MAX_DISPATCHES = 2


def next_files(repo: Path, payload: dict[str, Any]) -> dict[str, Any]:
    worktree_name = payload.get("worktree")
    if not isinstance(worktree_name, str):
        raise ValidationError("worktree 必須是字串")
    state = load_state(repo, worktree_name)
    if state["status"] != "prepared":
        raise ValidationError("這次執行已經驗證過，不能再派工")

    dispatches = state.setdefault("dispatches", {})
    reported = {outcome["path"] for outcome in load_outcomes(repo, state)}
    pending = []
    for path in state["files"]:
        if path in reported:
            continue
        if dispatches.get(path, 0) < MAX_DISPATCHES:
            pending.append(path)
            continue
        save_outcome(
            repo,
            state,
            {
                "path": path,
                "status": "failed",
                "message": f"子代理派出 {MAX_DISPATCHES} 次都沒有回報結果",
                "blocked_declarations": [],
            },
        )
    batch = pending[:BATCH_SIZE]
    if not batch:
        outcomes = load_outcomes(repo, state)
        failed = sum(outcome["status"] == "failed" for outcome in outcomes)
        return {
            "status": "all-reported",
            "completed": len(outcomes) - failed,
            "failed": failed,
        }
    for path in batch:
        dispatches[path] = dispatches.get(path, 0) + 1
    save_state(repo, state)
    return {
        "status": "dispatch",
        "worktree": state["worktree"],
        "files": batch,
        "remaining_after_batch": len(pending) - len(batch),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True, type=Path)
    arguments = parser.parse_args()
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise ValidationError("輸入必須是 JSON 物件")
        result = next_files(arguments.repo.resolve(), payload)
    except (ValidationError, json.JSONDecodeError, OSError) as error:
        result = {"status": "rejected", "message": str(error)}
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
