"""各流程的 PreToolUse 檢查共用：解析路徑，以及把判斷結果轉成 Claude Code 的格式。"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

# 回傳 None 代表不干預，交給 Claude Code 原本的權限設定。
Decide = Callable[[dict[str, Any], Path], tuple[str, str] | None]


def relative_path(root: Path, cwd: Path, value: str) -> str | None:
    """解析符號連結與 `..` 後，回傳專案內的相對路徑；在專案外則回傳 None。"""
    path = (cwd / value).resolve()
    return path.relative_to(root).as_posix() if path.is_relative_to(root) else None


def secret_file(name: str) -> bool:
    return (name == ".env" or name.startswith(".env.")) and name != ".env.example"


def run(decide: Decide) -> None:
    root = Path(os.environ["CLAUDE_PROJECT_DIR"]).resolve()
    decision = decide(json.load(sys.stdin), root)
    if decision is None:
        return
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": decision[0],
                    "permissionDecisionReason": decision[1],
                }
            },
            ensure_ascii=False,
        )
    )
