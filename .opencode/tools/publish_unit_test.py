"""提交已驗證的候選測試、推送分支並建立 Draft PR。"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from pull_request_platforms import (
    PlatformError,
    PullRequestPublisher,
    select_publisher,
)
from unit_test_worktree import (
    WorktreeError,
    content_hash,
    read_validations,
    resolve_worktree,
)

GIT_TIMEOUT_SECONDS = 120
BRANCH_PREFIX = "opencode/unit-test"

_ACTIVE_PROCESS: subprocess.Popen[str] | None = None
_CANCEL_REQUESTED = False


class RequestError(RuntimeError):
    """可安全回傳給代理的輸入或環境錯誤。"""


class ValidationRequiredError(RequestError):
    """目前的測試檔沒有對應的通過紀錄。"""


@dataclass(frozen=True)
class Publication:
    worktree: Path
    relative_worktree: str
    target_class: str
    test_file: str
    remote: str
    base_branch: str
    branch: str


def cancelled() -> bool:
    return _CANCEL_REQUESTED


def terminate_process(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=5)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def request_cancellation(_signum: int, _frame: object | None) -> None:
    global _CANCEL_REQUESTED
    _CANCEL_REQUESTED = True
    if _ACTIVE_PROCESS is not None:
        terminate_process(_ACTIVE_PROCESS)


def install_signal_handlers() -> None:
    signal.signal(signal.SIGTERM, request_cancellation)
    signal.signal(signal.SIGINT, request_cancellation)


def run_command(
    command: list[str],
    *,
    cwd: Path,
    timeout: int,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    global _ACTIVE_PROCESS
    if cancelled():
        return subprocess.CompletedProcess(command, 130, "", "工作已取消")
    try:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        raise RequestError(f"找不到必要指令：{command[0]}") from exc
    _ACTIVE_PROCESS = process
    try:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
            return_code = process.returncode
        except subprocess.TimeoutExpired:
            terminate_process(process)
            stdout, stderr = process.communicate()
            return_code = 124
        if cancelled():
            return_code = 130
            stderr = (stderr + "\n工作已取消").lstrip("\n")
        return subprocess.CompletedProcess(command, return_code, stdout, stderr)
    finally:
        _ACTIVE_PROCESS = None


def command_failure(
    result: subprocess.CompletedProcess[str], message: str
) -> RequestError:
    detail = (result.stdout + result.stderr).strip()[-4_000:]
    return RequestError(message + (f"：{detail}" if detail else ""))


def checked_command(
    command: list[str],
    *,
    cwd: Path,
    timeout: int,
    message: str,
    env: dict[str, str] | None = None,
) -> str:
    result = run_command(command, cwd=cwd, timeout=timeout, env=env)
    if result.returncode != 0:
        raise command_failure(result, message)
    return result.stdout.strip()


def git(repo: Path, *arguments: str, message: str = "Git 指令失敗") -> str:
    return checked_command(
        ["git", "-C", str(repo), *arguments],
        cwd=repo,
        timeout=GIT_TIMEOUT_SECONDS,
        message=message,
    )


def candidate_path(target_class: str) -> PurePosixPath:
    package, _, simple_name = target_class.rpartition(".")
    return PurePosixPath(
        "src", "test", "java", *package.split("."), f"{simple_name}Test.java"
    )


def upstream(repo: Path) -> tuple[str, str]:
    value = git(
        repo,
        "rev-parse",
        "--abbrev-ref",
        "--symbolic-full-name",
        "@{upstream}",
        message="目前分支沒有 upstream，無法決定推送 remote 與 PR base",
    )
    remote, separator, base_branch = value.partition("/")
    if not separator or not remote or not base_branch:
        raise RequestError(f"無法解析目前分支 upstream：{value}")
    return remote, base_branch


def load_publication(repo: Path, data: dict[str, Any]) -> Publication:
    target_class = data["target_class"]
    relative = PurePosixPath(data["worktree"])
    remote, base_branch = upstream(repo)
    return Publication(
        worktree=resolve_worktree(repo, relative.as_posix()),
        relative_worktree=relative.as_posix(),
        target_class=target_class,
        test_file=candidate_path(target_class).as_posix(),
        remote=remote,
        base_branch=base_branch,
        branch=f"{BRANCH_PREFIX}/{relative.name}",
    )


def require_validation(publication: Publication) -> None:
    """只發布最新一次驗證通過、且之後沒有再改過的測試檔。"""
    validations = [
        record
        for record in read_validations(publication.worktree)
        if record["target_class"] == publication.target_class
    ]
    if not validations:
        raise ValidationRequiredError("候選測試尚未經過 validate_unit_test 驗證")
    latest = validations[-1]
    if latest["status"] != "validation-passed":
        raise ValidationRequiredError(f"最新一次驗證沒有通過：{latest['status']}")
    if content_hash(publication.worktree / publication.test_file) != latest["test_sha256"]:
        raise ValidationRequiredError("測試檔在驗證通過後又被修改，必須重新驗證")


def commit_candidate(publication: Publication) -> str:
    git(
        publication.worktree,
        "switch",
        "--quiet",
        "-c",
        publication.branch,
        message=f"無法建立發布分支 {publication.branch}",
    )
    git(
        publication.worktree,
        "add",
        "--",
        publication.test_file,
        message="無法暫存候選測試",
    )
    git(
        publication.worktree,
        "-c",
        "commit.gpgSign=false",
        "commit",
        "--quiet",
        "--only",
        "-m",
        f"新增 {publication.target_class} 單元測試",
        "--",
        publication.test_file,
        message="無法建立候選測試提交",
    )
    return git(publication.worktree, "rev-parse", "HEAD").lower()


def push_branch(publication: Publication) -> None:
    result = run_command(
        [
            "git",
            "-C",
            str(publication.worktree),
            "push",
            "--set-upstream",
            publication.remote,
            publication.branch,
        ],
        cwd=publication.worktree,
        timeout=GIT_TIMEOUT_SECONDS,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )
    if result.returncode != 0:
        raise command_failure(result, f"無法推送分支 {publication.branch}")


def create_draft_pr(
    publication: Publication, publisher: PullRequestPublisher
) -> str:
    body = (
        f"受測類別：`{publication.target_class}`\n\n"
        f"測試檔案：`{publication.test_file}`\n\n"
        "候選測試已由 validate_unit_test 完成本機驗證。\n"
    )
    return publisher.create_draft(
        worktree=publication.worktree,
        base=publication.base_branch,
        head=publication.branch,
        title=f"test: 新增 {publication.target_class} 單元測試",
        body=body,
    )


def publish(publication: Publication) -> dict[str, Any]:
    require_validation(publication)
    publisher = select_publisher(
        publication.worktree, publication.remote, run=run_command
    )
    publisher.check_ready(publication.worktree)
    commit_sha = commit_candidate(publication)
    push_branch(publication)
    pr_url = create_draft_pr(publication, publisher)
    return {
        "status": "draft-pr-created",
        "platform": publisher.name,
        "target_class": publication.target_class,
        "test_file": publication.test_file,
        "worktree": publication.relative_worktree,
        "branch": publication.branch,
        "commit_sha": commit_sha,
        "pr_url": pr_url,
    }


def failure_status(error: Exception) -> str:
    if cancelled():
        return "cancelled"
    if isinstance(error, ValidationRequiredError):
        return "validation-required"
    return "publication-failed"


def main() -> int:
    install_signal_handlers()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    args = parser.parse_args()
    publication: Publication | None = None
    try:
        repo = Path(args.repo).resolve()
        publication = load_publication(repo, json.load(sys.stdin))
        result = publish(publication)
        successful = True
    except (RequestError, WorktreeError, PlatformError, OSError, UnicodeError) as exc:
        result: dict[str, Any] = {
            "status": failure_status(exc),
            "message": str(exc),
        }
        if publication is not None:
            result["worktree"] = publication.relative_worktree
        successful = False
    except Exception as exc:  # noqa: BLE001 - CLI 邊界必須回傳有效 JSON
        result = {"status": "internal-error", "message": str(exc)}
        successful = False
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if successful else 3


if __name__ == "__main__":
    raise SystemExit(main())
