# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "tree-sitter==0.26.1",
#   "tree-sitter-java==0.23.5",
# ]
# ///

"""取出下一批還沒有結果的檔案（大檔案則是其中幾份）並記錄派工次數；全部有結果時回報完成。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from java_parts import ready
from javadoc_parts import assemble, load_large_file, load_part, save_part
from submit_javadoc import save_outcome
from validate_javadocs import (
    ValidationError,
    load_outcomes,
    load_state,
    resolve_worktree,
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
    worktree = resolve_worktree(repo, worktree_name)
    silent = f"子代理派出 {MAX_DISPATCHES} 次都沒有回報結果"
    # 每一項是派工次數的名稱與給子代理的提示詞。
    pending: list[tuple[str, str]] = []
    waiting = 0
    for path in state["files"]:
        if path in reported:
            continue
        prompt = f"worktree: {state['worktree']}\npath: {path}"
        large = load_large_file(worktree, state, path)
        if large is None:
            if dispatches.get(path, 0) < MAX_DISPATCHES:
                pending.append((path, prompt))
                continue
            save_outcome(
                repo,
                state,
                {
                    "path": path,
                    "status": "failed",
                    "message": silent,
                    "blocked_declarations": [],
                },
            )
            continue
        done = set()
        for number in range(1, len(large.parts) + 1):
            result = load_part(repo, state, path, number)
            if result["status"] == "draft" and dispatches.get(f"{path}#{number}", 0) >= MAX_DISPATCHES:
                result["status"], result["message"] = "failed", silent
                save_part(repo, state, path, number, result)
            if result["status"] != "draft":
                done.add(number - 1)
        if len(done) == len(large.parts):
            save_outcome(repo, state, assemble(repo, worktree, state, large))
            continue
        # 上一批已經全部結束，沒有進行中的份。被呼叫的先寫，呼叫它的才看得到說明。
        free = ready(large.parts, done)
        waiting += len(large.parts) - len(done) - len(free)
        pending += [(f"{path}#{index + 1}", f"{prompt}\npart: {index + 1}") for index in free]
    batch = pending[:BATCH_SIZE]
    if not batch:
        outcomes = load_outcomes(repo, state)
        failed = sum(outcome["status"] == "failed" for outcome in outcomes)
        return {
            "status": "all-reported",
            "completed": len(outcomes) - failed,
            "failed": failed,
        }
    for key, _ in batch:
        dispatches[key] = dispatches.get(key, 0) + 1
    save_state(repo, state)
    return {
        "status": "dispatch",
        "prompts": [prompt for _, prompt in batch],
        "remaining_after_batch": len(pending) - len(batch) + waiting,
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
