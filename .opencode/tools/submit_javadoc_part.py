# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "tree-sitter==0.26.1",
#   "tree-sitter-java==0.23.5",
# ]
# ///

"""收下大檔案其中一份的 Javadoc；沒有漏寫、格式都合格才算完成。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from apply_javadocs import ApplyError, check_encoding, normalize_javadoc
from javadoc_parts import open_part, part_problems, save_part
from javadoc_style import StyleError
from validate_javadocs import ValidationError


def submit(repo: Path, payload: dict[str, Any]) -> dict[str, Any]:
    state, large, number, result = open_part(
        repo, payload.get("worktree"), payload.get("path"), payload.get("part")
    )
    failure = payload.get("failure") or ""
    if not isinstance(failure, str):
        raise ValidationError("failure 必須是字串")
    if failure.strip():
        result["status"], result["message"] = "failed", failure.strip()
        save_part(repo, state, large.path, number, result)
        return {"status": "recorded"}

    ordinals = {
        (item.line, item.name): str(ordinal) for ordinal, item in large.targets(number).items()
    }
    for field, saved, other in (
        ("changes", result["javadocs"], result["blocked"]),
        ("blocked_declarations", result["blocked"], result["javadocs"]),
    ):
        items = payload.get(field) or []
        if not isinstance(items, list):
            raise ValidationError(f"{field} 必須是陣列")
        for item in items:
            key = "javadoc" if field == "changes" else "reason"
            if not isinstance(item, dict) or not isinstance(item.get(key), str):
                raise ValidationError(f"{field} 的每一項都要有 line、name 與 {key}")
            line, name = item.get("line"), item.get("name")
            if not isinstance(line, int) or not isinstance(name, str):
                raise ValidationError(f"{field} 的每一項都要有 line、name 與 {key}")
            if (line, name) not in ordinals:
                raise ValidationError(f"{name}@{line} 不是這一份要處理的宣告")
            ordinal = ordinals[line, name]
            if field == "changes":
                check_encoding(item[key], large.codec)
            saved[ordinal] = normalize_javadoc(item[key]) if field == "changes" else item[key]
            # 同一個宣告以最後一次交的為準。
            other.pop(ordinal, None)
    problems = part_problems(large, number, result, state)
    if not problems:
        result["status"] = "completed"
    # 不合格也先保存，下次只要交有問題的宣告。
    save_part(repo, state, large.path, number, result)
    if problems:
        return {"status": "incomplete", "message": problems}
    return {"status": "recorded"}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True, type=Path)
    arguments = parser.parse_args()
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise ValidationError("輸入必須是 JSON 物件")
        result = submit(arguments.repo.resolve(), payload)
    except (
        ApplyError, ValidationError, StyleError, json.JSONDecodeError, OSError
    ) as error:
        result = {"status": "rejected", "message": str(error)}
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
