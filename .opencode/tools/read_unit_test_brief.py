"""把任務單的規則分批交給子代理。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from unit_test_brief import brief_batch, read_brief
from unit_test_worktree import WorktreeError, resolve_worktree


def read(repo: Path, data: dict[str, Any]) -> dict[str, Any]:
    brief = read_brief(resolve_worktree(repo, data["worktree"]))
    if brief is None or brief["target_class"] != data["target_class"]:
        raise WorktreeError("這個工作樹沒有此型別的任務單")
    return {"status": "brief", **brief_batch(brief, data["batch"])}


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
