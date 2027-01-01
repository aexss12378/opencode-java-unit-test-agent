"""把任務單的規則分批交給子代理。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from maven_layout import find_module, source_path, candidate_file
from unit_test_brief import brief_batch, read_brief
from unit_test_survivors import REJECTED, reviewed
from unit_test_worktree import WorktreeError, read_submission, resolve_worktree, utf8_copies


def read(repo: Path, data: dict[str, Any]) -> dict[str, Any]:
    worktree = resolve_worktree(repo, data["worktree"])
    brief = read_brief(worktree)
    if brief is None or brief["target_class"] != data["target_class"]:
        raise WorktreeError("這個工作樹沒有此型別的任務單")
    result = {"status": "brief", **brief_batch(brief, data["batch"])}
    submission = read_submission(worktree)
    if data["batch"] == 1:
        name = data["target_class"]
        module = find_module(worktree, name)
        result["source_file"] = source_path(worktree, name).as_posix()
        result["test_file"] = candidate_file(module, name).as_posix()
        copies = utf8_copies(worktree)
        if copies.is_dir():
            result["utf8_sources"] = copies.relative_to(repo).as_posix()
    if data["batch"] == 1 and submission and submission["outcome"] == "passed":
        returned = [
            {name: item[name] for name in ("line", "original", "mutated", "reason")}
            for item in reviewed(worktree, submission)
            if item.get("verdict") == REJECTED
        ]
        if returned:
            result["returned_survivors"] = returned
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    args = parser.parse_args()
    try:
        result = read(Path(args.repo).resolve(), json.load(sys.stdin))
    except (WorktreeError, OSError, ValueError) as exc:
        result = {"status": "brief-failed", "message": str(exc)}
    except Exception as exc:  # noqa: BLE001 - CLI 邊界需回傳結構化錯誤
        result = {"status": "internal-error", "message": str(exc)}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "brief" else 3


if __name__ == "__main__":
    raise SystemExit(main())
