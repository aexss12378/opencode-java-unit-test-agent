"""單元測試工作樹的路徑檢查與流程紀錄，供準備、驗證、提交與發布工具共用。

驗證與提交紀錄放在各工作樹專屬的 Git 目錄（`.git/worktrees/<名稱>/`）：子代理只能編輯
工作樹內的測試檔，因此改不到紀錄；紀錄也不會進入提交，並在移除工作樹時一併刪除。
每次 `/unit-test` 的類別清單則放在主專案的 Git 目錄。
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from unit_test_records import Run, Submission, ValidationRecord

WORKTREE_DIRECTORY = "unit-test-worktrees"
VALIDATION_LOG_NAME = "opencode-unit-test-validations.jsonl"
BRIEF_NAME = "opencode-unit-test-brief.json"
SUBMISSION_NAME = "opencode-unit-test-submission.json"
RUN_DIRECTORY = "opencode-unit-test-runs"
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


def utf8_copies(worktree: Path) -> Path:
    """不是 UTF-8 的正式原始碼轉成 UTF-8 的副本；內建讀檔只認得 UTF-8。"""
    return worktree.with_name(f"{worktree.name}.utf8")


def content_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git_directory(repo: Path, option: str = "--absolute-git-dir") -> Path:
    try:
        result = subprocess.run(
            ["git", "rev-parse", option],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise WorktreeError("無法執行 Git 以取得 Git 目錄") from exc
    if result.returncode != 0:
        raise WorktreeError(f"無法取得 Git 目錄：{result.stderr.strip()[-2_000:]}")
    return (repo / result.stdout.strip()).resolve()


def validation_log(worktree: Path) -> Path:
    return git_directory(worktree) / VALIDATION_LOG_NAME


def read_validations(worktree: Path) -> list[ValidationRecord]:
    log = validation_log(worktree)
    if not log.exists():
        return []
    try:
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    except json.JSONDecodeError as exc:
        raise WorktreeError("驗證紀錄已損毀") from exc


def append_validation(worktree: Path, record: ValidationRecord) -> None:
    with validation_log(worktree).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")


def read_record(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        return cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))
    except json.JSONDecodeError as exc:
        raise WorktreeError(f"紀錄已損毀：{path.name}") from exc


def write_record(path: Path, record: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")


def brief_file(worktree: Path) -> Path:
    """協調代理寫的任務單；放在 Git 目錄，子代理改不到。"""
    return git_directory(worktree) / BRIEF_NAME


def submission_file(worktree: Path) -> Path:
    return git_directory(worktree) / SUBMISSION_NAME


def read_submission(worktree: Path) -> Submission | None:
    return cast(Submission | None, read_record(submission_file(worktree)))


def write_submission(worktree: Path, submission: Submission) -> None:
    write_record(submission_file(worktree), submission)


def run_file(repo: Path, run_id: str) -> Path:
    return git_directory(repo, "--git-common-dir") / RUN_DIRECTORY / f"{run_id}.json"


def read_run(path: Path) -> Run | None:
    return cast(Run | None, read_record(path))


def write_run(path: Path, run: Run) -> None:
    write_record(path, run)
