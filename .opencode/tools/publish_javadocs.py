# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "tree-sitter==0.26.1",
#   "tree-sitter-java==0.23.5",
# ]
# ///

"""以可替換發布介面提交、推送並建立 Draft PR。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from javadoc_records import Validation
from javadoc_worktree import JavadocError, git, load_state, resolve_worktree, save_state
from pull_request_platforms import PlatformError, select_publisher


def pr_body(validation: Validation) -> str:
    changed = validation["changed_files"]
    failed = validation["failed_files"]
    blocked = validation["blocked_declarations"]
    lines = [
        "## 摘要",
        "",
        f"- 已變更 Java 檔案：{len(changed)}",
        f"- 未完成檔案：{len(failed)}",
        f"- 規格衝突宣告：{len(blocked)}",
        "",
        "## 驗證",
        "",
    ]
    lines.extend(f"- `{item['command']}`：通過" for item in validation["commands"])
    if validation.get("java_note"):
        lines.append(f"- {validation['java_note']}")
    if failed:
        lines.extend(["", "## 未完成檔案", ""])
        lines.extend(f"- `{item['path']}`：" + item["reason"].replace("\n", "\n  ") for item in failed)
    if blocked:
        lines.extend(["", "## 規格與原始碼衝突", ""])
        lines.extend(
            f"- `{item['path']}` `{item['name']}`：{item['reason']}" for item in blocked
        )
    lines.extend(["", "此 PR 僅供人類審查；不會自動轉為 Ready 或合併。"])
    return "\n".join(lines)


def publish(repo: Path, payload: dict[str, Any]) -> dict[str, Any]:
    worktree_name = payload.get("worktree")
    publisher_name = payload.get("publisher", "auto")
    if not isinstance(worktree_name, str):
        raise JavadocError("worktree 必須是字串")
    if not isinstance(publisher_name, str):
        raise JavadocError("publisher 必須是字串")
    state = load_state(repo, worktree_name)
    validation = state["validation"]
    if state["status"] != "validated" or validation is None:
        raise JavadocError("必須先通過 validate_javadocs")
    worktree = resolve_worktree(repo, worktree_name)
    changed = validation["changed_files"]

    actual = [
        line
        for line in git(
            worktree, "diff", "--name-only", state["base_sha"], "--"
        ).splitlines()
        if line
    ]
    if actual != changed:
        raise JavadocError("驗證後的檔案差異已改變")
    if not changed:
        state["status"] = "published"
        state["publication"] = {"status": "no-changes"}
        save_state(repo, state)
        git(
            repo,
            "worktree",
            "remove",
            str(worktree),
            message="無法清理無變更的 Javadoc worktree",
        )
        return {
            "status": "no-changes",
            "message": "沒有需要提交的 Javadoc 變更",
            "failed_files": validation["failed_files"],
        }

    publisher = select_publisher(worktree, "origin", publisher_name)
    publisher.check_ready(worktree)
    git(worktree, "add", "--", *changed, message="無法暫存 Javadoc 檔案")
    staged = [
        line
        for line in git(worktree, "diff", "--cached", "--name-only", "--").splitlines()
        if line
    ]
    if staged != changed:
        raise JavadocError("暫存範圍與驗證結果不一致")
    git(
        worktree,
        "commit",
        "-m",
        "docs: refresh Javadocs",
        message="無法建立 Javadoc 提交",
    )
    commit_sha = git(worktree, "rev-parse", "HEAD")
    git(
        worktree,
        "push",
        "-u",
        "origin",
        state["branch"],
        message="無法推送 Javadoc 分支",
    )
    remote = git(
        worktree,
        "ls-remote",
        "origin",
        f"refs/heads/{state['branch']}",
        message="無法驗證遠端 Javadoc 分支",
    )
    remote_sha = remote.split()[0] if remote.split() else ""
    if remote_sha != commit_sha:
        raise JavadocError("遠端分支 SHA 與本機提交不一致")

    url = publisher.create_draft(
        worktree=worktree,
        base=state["default_branch"],
        head=state["branch"],
        title="docs: refresh Javadocs",
        body=pr_body(validation),
    )
    verified = publisher.verify(worktree=worktree, url=url, expected_sha=commit_sha)
    state["status"] = "published"
    state["publication"] = {
        "status": "published",
        "url": url,
        "commit_sha": commit_sha,
        "publisher": publisher.name,
    }
    save_state(repo, state)
    cleanup_warning = None
    try:
        git(
            repo,
            "worktree",
            "remove",
            str(worktree),
            message="Draft PR 已建立，但無法清理 Javadoc worktree",
        )
    except JavadocError as error:
        cleanup_warning = str(error)
    return {
        "status": "published",
        "url": url,
        "branch": state["branch"],
        "commit_sha": commit_sha,
        "is_draft": verified["isDraft"],
        "changed_files": changed,
        "failed_files": validation["failed_files"],
        "blocked_declarations": validation["blocked_declarations"],
        "cleanup_warning": cleanup_warning,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True, type=Path)
    arguments = parser.parse_args()
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise JavadocError("輸入必須是 JSON 物件")
        result = publish(arguments.repo.resolve(), payload)
    except (JavadocError, PlatformError, json.JSONDecodeError, OSError) as error:
        result = {"status": "rejected", "message": str(error)}
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
