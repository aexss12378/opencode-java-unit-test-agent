# /// script
# requires-python = ">=3.11"
# ///

"""建立 Javadoc 專用分支、worktree 與 Java 檔案清單。"""

from __future__ import annotations

import argparse
import json
import re
import sys
import uuid
from pathlib import Path
from typing import Any

from java_environment import JavaEnvironmentError
from javadoc_builds import find_builds, project_files
from javadoc_records import State
from javadoc_style import StyleError, prepare_style_tool
from javadoc_worktree import JavadocError, git, normalize_path, run_command, save_state
from maven_layout import source_codec


def lossless(file: Path) -> bool:
    """依判斷的編碼讀出再寫回，內容必須完全相同。"""
    content = file.read_bytes()
    codec = source_codec(content, file)
    try:
        return content.decode(codec).encode(codec) == content
    except UnicodeError:
        return False


def java_files(root: Path, target_path: str | None = None) -> list[str]:
    tracked = git(
        root, "-c", "core.quotePath=false", "ls-files", message="無法列出 Git 追蹤檔案"
    ).splitlines()
    files = sorted(
        path
        for path in project_files(root, tracked)
        if (root / path).is_file() and not (root / path).is_symlink()
    )
    if target_path is None:
        return files
    target = normalize_path(target_path)
    if target not in files:
        raise JavadocError(f"指定檔案不是 Git 追蹤的 Maven 正式 Java 檔案：{target}")
    return [target]


def remote_default_branch(repo: Path) -> tuple[str, str]:
    git(repo, "fetch", "--prune", "origin", message="無法更新 origin")
    reference = git(
        repo,
        "ls-remote",
        "--symref",
        "origin",
        "HEAD",
        message="無法查詢 origin 的遠端預設分支",
    )
    match = re.search(r"(?m)^ref:\s+refs/heads/(\S+)\s+HEAD$", reference)
    if match is None:
        raise JavadocError("無法辨識 origin 的遠端預設分支")
    branch = match.group(1)
    if not re.fullmatch(r"[A-Za-z0-9._/-]+", branch):
        raise JavadocError("遠端預設分支名稱不合法")
    return branch, git(repo, "rev-parse", f"origin/{branch}")


def prepare(repo: Path, payload: dict[str, Any]) -> dict[str, Any]:
    if not (repo / ".git").exists():
        raise JavadocError("目前工作目錄必須是 Git 專案的根目錄")
    target = payload.get("target_path")
    if target is not None and not isinstance(target, str):
        raise JavadocError("target_path 必須是字串")

    default_branch, base_sha = remote_default_branch(repo)
    run_id = str(uuid.uuid4())
    relative = f"javadoc-worktrees/{run_id}"
    worktree = repo / relative
    branch = f"opencode/javadoc/{run_id}"
    worktree.parent.mkdir(parents=True, exist_ok=True)
    git(
        repo,
        "worktree",
        "add",
        "-b",
        branch,
        str(worktree),
        base_sha,
        message="無法建立 Javadoc worktree",
    )
    try:
        files = java_files(worktree, target)
        # 缺少 JDK 或專案編譯不過時在這裡就停止，不要等代理寫完 Javadoc 才發現無法驗證。
        builds, environments, skipped = find_builds(worktree, files, run_command)
        # 有些專案編譯時會改寫有追蹤的檔案，還原後才不會被當成範圍外的變更。
        git(worktree, "restore", ".", message="無法還原編譯造成的變更")
        unreadable = [path for path in files if not lossless(worktree / path)]
        skipped += [
            {"path": path, "reason": "無法判斷檔案的文字編碼，寫入可能改到原本的內容"}
            for path in unreadable
            if path not in {item["path"] for item in skipped}
        ]
        files = sorted(set(files) - {item["path"] for item in skipped})
        if not files:
            reasons = dict.fromkeys(item["reason"] for item in skipped)
            raise JavadocError("；".join(reasons) or "找不到 Maven 正式 Java 檔案")
        style_tool = prepare_style_tool(
            worktree / builds[0]["directory"],
            max(environments, key=lambda item: item.version),
            run_command,
        )
        state: State = {
            "version": 4,
            "run_id": run_id,
            "worktree": relative,
            "branch": branch,
            "default_branch": default_branch,
            "base_sha": base_sha,
            "status": "prepared",
            "files": files,
            "builds": builds,
            "skipped_files": skipped,
            "validation": None,
            "style_tool": style_tool,
        }
        save_state(repo, state)
    except Exception:
        git(
            repo,
            "worktree",
            "remove",
            "--force",
            str(worktree),
            message="準備失敗且無法清理 worktree",
        )
        git(repo, "branch", "-D", branch, message="準備失敗且無法清理分支")
        raise
    return {
        "status": "prepared",
        "worktree": relative,
        "branch": branch,
        "base_branch": default_branch,
        "base_sha": base_sha,
        "files": [{"path": path} for path in files],
        "skipped_files": skipped,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True, type=Path)
    arguments = parser.parse_args()
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise JavadocError("輸入必須是 JSON 物件")
        result = prepare(arguments.repo.resolve(), payload)
    except (JavadocError, JavaEnvironmentError, StyleError, json.JSONDecodeError, OSError) as error:
        result = {"status": "rejected", "message": str(error)}
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
