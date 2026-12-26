# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "tree-sitter==0.26.1",
#   "tree-sitter-java==0.23.5",
# ]
# ///

"""讀取大檔案其中一份：要寫的宣告、一起讀的成員，以及呼叫到的宣告目前的說明。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from javadoc_parts import brief, open_part
from validate_javadocs import ValidationError


def read(repo: Path, payload: dict[str, Any]) -> dict[str, Any]:
    state, large, number, _ = open_part(
        repo, payload.get("worktree"), payload.get("path"), payload.get("part")
    )
    return {"brief": brief(repo, state, large, number)}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True, type=Path)
    arguments = parser.parse_args()
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise ValidationError("輸入必須是 JSON 物件")
        result = read(arguments.repo.resolve(), payload)
    except (ValidationError, json.JSONDecodeError, OSError) as error:
        result = {"status": "rejected", "message": str(error)}
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
