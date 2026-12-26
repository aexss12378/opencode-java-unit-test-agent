"""Javadoc 流程共用的指令執行、Git、執行狀態與工作樹位置。"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

from javadoc_records import State


class JavadocError(RuntimeError):
    """可安全回傳給代理的輸入、狀態或環境錯誤。"""


def run_command(
    arguments: list[str],
    *,
    cwd: Path,
    timeout: int,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """回傳執行結果，由呼叫端判斷是否失敗；逾時的結束碼為 124。"""
    try:
        return subprocess.run(
            arguments,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            env=env,
        )
    except FileNotFoundError as error:
        raise JavadocError(f"找不到必要指令：{arguments[0]}") from error
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(arguments, 124, "", f"指令逾時：{' '.join(arguments)}")


def command(
    arguments: list[str],
    *,
    cwd: Path,
    message: str,
    timeout: int = 120,
    environment: dict[str, str] | None = None,
) -> str:
    result = run_command(arguments, cwd=cwd, timeout=timeout, env=environment)
    if result.returncode != 0:
        detail = (result.stdout + result.stderr).strip()[-4_000:]
        raise JavadocError(message + (f"：{detail}" if detail else ""))
    return result.stdout.strip()


def git(repo: Path, *arguments: str, message: str = "Git 指令失敗") -> str:
    return command(["git", "-C", str(repo), *arguments], cwd=repo, message=message)


def git_blob(repo: Path, revision: str, path: str) -> bytes:
    result = subprocess.run(
        ["git", "-C", str(repo), "show", f"{revision}:{path}"],
        cwd=repo,
        capture_output=True,
        timeout=120,
        check=False,
    )
    if result.returncode != 0:
        raise JavadocError(f"無法讀取基準檔案：{path}")
    return result.stdout


def git_directory(repo: Path) -> Path:
    """主要工作樹的 .git；從其他工作樹執行時也相同。"""
    common = Path(git(repo, "rev-parse", "--git-common-dir"))
    if not common.is_absolute():
        common = repo / common
    return common.resolve()


def normalize_path(value: str) -> str:
    raw = value.strip().removeprefix("@")
    relative = PurePosixPath(raw)
    if (
        "\\" in raw
        or relative.is_absolute()
        or any(part in ("", ".", "..") for part in relative.parts)
    ):
        raise JavadocError("必須使用專案相對的正斜線路徑")
    return relative.as_posix()


def state_file(repo: Path, worktree: str) -> Path:
    parts = PurePosixPath(normalize_path(worktree)).parts
    if len(parts) != 2 or parts[0] != "javadoc-worktrees":
        raise JavadocError("worktree 格式不正確")
    return git_directory(repo) / "opencode-javadoc" / f"{parts[1]}.json"


def load_state(repo: Path, worktree: str) -> State:
    path = state_file(repo, worktree)
    if not path.is_file():
        raise JavadocError("找不到 Javadoc 執行狀態")
    state: State = json.loads(path.read_text(encoding="utf-8"))
    if state["worktree"] != normalize_path(worktree):
        raise JavadocError("執行狀態與 worktree 不一致")
    return state


def save_state(repo: Path, state: State) -> None:
    destination = state_file(repo, state["worktree"])
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(dir=destination.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(state, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def resolve_worktree(repo: Path, relative: str) -> Path:
    worktree = repo.joinpath(*PurePosixPath(relative).parts).resolve()
    if worktree.parent != (repo / "javadoc-worktrees").resolve() or not worktree.is_dir():
        raise JavadocError("Javadoc worktree 不存在或路徑不合法")
    return worktree
