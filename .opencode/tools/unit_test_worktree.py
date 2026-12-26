"""單元測試工作樹的路徑檢查與驗證紀錄，供驗證與發布工具共用。

紀錄放在各工作樹專屬的 Git 目錄（`.git/worktrees/<名稱>/`）：子代理只能編輯工作樹內的
測試檔，因此改不到紀錄；紀錄也不會進入提交，並在移除工作樹時一併刪除。
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

WORKTREE_DIRECTORY = "unit-test-worktrees"
VALIDATION_LOG_NAME = "opencode-unit-test-validations.jsonl"
GIT_TIMEOUT_SECONDS = 120


class WorktreeError(RuntimeError):
    """可安全回傳給代理的工作樹錯誤。"""


def resolve_worktree(repo: Path, relative: str) -> Path:
    """只接受 `unit-test-worktrees/` 正下方的既有 Git 工作樹，避免指到主專案或其他目錄。"""
    root = (repo / WORKTREE_DIRECTORY).resolve()
    worktree = (repo / relative).resolve()
    # 工作樹根目錄的 .git 是檔案；沒有它時，Git 會往上找到主專案。
    if worktree.parent != root or not (worktree / ".git").is_file():
        raise WorktreeError(f"worktree 必須是 {WORKTREE_DIRECTORY}/ 內由準備工具建立的工作樹：{relative}")
    return worktree


def content_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validation_log(worktree: Path) -> Path:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--absolute-git-dir"],
            cwd=worktree,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise WorktreeError("無法執行 Git 以取得工作樹的 Git 目錄") from exc
    if result.returncode != 0:
        raise WorktreeError(f"無法取得工作樹的 Git 目錄：{result.stderr.strip()[-2_000:]}")
    return Path(result.stdout.strip()) / VALIDATION_LOG_NAME


def read_validations(worktree: Path) -> list[dict[str, Any]]:
    log = validation_log(worktree)
    if not log.exists():
        return []
    try:
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    except json.JSONDecodeError as exc:
        raise WorktreeError("驗證紀錄已損毀") from exc


def append_validation(worktree: Path, record: dict[str, Any]) -> None:
    with validation_log(worktree).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")
