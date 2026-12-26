# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "tree-sitter==0.26.1",
#   "tree-sitter-java==0.23.5",
# ]
# ///

"""記錄單一檔案的 Javadoc 結果；宣告完成的檔案要當場通過檢查才會記錄。"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from javadoc_records import Outcome, PartResult, State
from javadoc_style import StyleError
from validate_javadocs import (
    ValidationError,
    check_files,
    load_state,
    normalize_path,
    outcome_file,
    resolve_worktree,
)


def save_record(destination: Path, record: Outcome | PartResult) -> None:
    destination.parent.mkdir(exist_ok=True)
    temporary = destination.with_name(f"{destination.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, destination)


def save_outcome(repo: Path, state: State, outcome: Outcome) -> None:
    save_record(outcome_file(repo, state, outcome["path"]), outcome)


def submit(repo: Path, payload: dict[str, Any]) -> dict[str, Any]:
    worktree_name, path_value = payload.get("worktree"), payload.get("path")
    if not isinstance(worktree_name, str) or not isinstance(path_value, str):
        raise ValidationError("worktree 與 path 必須是字串")
    state = load_state(repo, worktree_name)
    path = normalize_path(path_value)
    if state["status"] != "prepared" or path not in state["files"]:
        raise ValidationError("此檔案不在這次的處理範圍")
    if outcome_file(repo, state, path).is_file():
        raise ValidationError("此檔案已有結果，不需要再次回報")

    status, message = payload.get("status"), payload.get("message") or ""
    conflicts = payload.get("blocked_declarations") or []
    if status not in ("completed", "failed"):
        raise ValidationError("status 只能是 completed 或 failed")
    if not isinstance(message, str) or not isinstance(conflicts, list):
        raise ValidationError("message 必須是字串，blocked_declarations 必須是陣列")
    if status == "failed" and not message.strip():
        raise ValidationError("無法完成時必須在 message 說明具體原因")
    if status == "completed":
        worktree = resolve_worktree(repo, worktree_name)
        _, problems = check_files(worktree, state, {path: conflicts}, {})
        if problems:
            return {"status": "incomplete", "message": problems[path]}
    save_outcome(
        repo,
        state,
        {
            "path": path,
            "status": status,
            "message": message.strip(),
            "blocked_declarations": conflicts,
        },
    )
    return {"status": "recorded", "path": path}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True, type=Path)
    arguments = parser.parse_args()
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise ValidationError("輸入必須是 JSON 物件")
        result = submit(arguments.repo.resolve(), payload)
    except (ValidationError, StyleError, json.JSONDecodeError, OSError) as error:
        result = {"status": "rejected", "message": str(error)}
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
