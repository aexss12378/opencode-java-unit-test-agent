"""記下回答問題的人：由工具讀取已登入的帳號，不讓 AI 填寫。

只記帳號，不記 email，因為規格檔可能放在公開的儲存庫。這是回答當時那台電腦登入的帳號，
不是身分驗證：檔案有寫入權限的人都能改，改動要從 Git 紀錄追查。
"""

from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path

from java_environment import RunCommand
from pull_request_platforms import PlatformError, run_process, select_publisher

TIMEOUT_SECONDS = 30
# 平台 -> 顯示名稱、取得帳號的指令。
ACCOUNTS = {
    "github": ("GitHub", ["gh", "api", "user", "--jq", ".login"]),
    "gitlab": ("GitLab", ["glab", "api", "user"]),
    "azure-devops": ("Azure", ["az", "account", "show", "--query", "user.name", "--output", "tsv"]),
}


def without_email(name: str) -> str:
    """Azure 的帳號和有些人的 git 名稱是 email，只留 @ 前面。"""
    return " ".join(name.split()).partition("@")[0].strip()


def platform_account(repo: Path, run: RunCommand) -> str | None:
    try:
        platform, command = ACCOUNTS[select_publisher(repo, "origin", run=run).name]
        result = run(
            command, cwd=repo, timeout=TIMEOUT_SECONDS,
            env={**os.environ, "NO_COLOR": "1", "NO_PROMPT": "1", "GH_PROMPT_DISABLED": "1"},
        )
    except PlatformError:
        return None
    if result.returncode != 0:
        return None
    output = result.stdout
    if platform == "GitLab":
        # glab 沒有內建篩選，回傳整份使用者資料。
        match = re.search(r'"username"\s*:\s*"([^"]+)"', output)
        output = match[1] if match else ""
    name = without_email(output)
    return f"{platform} 帳號 {name}" if name else None


def account(repo: Path, run: RunCommand = run_process) -> str | None:
    """讀不到平台帳號時用 Git 設定的名字，並標明它沒有經過驗證。"""
    if found := platform_account(repo, run):
        return found
    result = run(["git", "-C", str(repo), "config", "user.name"], cwd=repo, timeout=TIMEOUT_SECONDS, env=None)
    name = without_email(result.stdout) if result.returncode == 0 else ""
    return f"Git 設定的名字 {name}（未驗證）" if name else None


def answer_record(repo: Path, who: str, run: RunCommand = run_process) -> str:
    """例如「GitHub 帳號 someone，2027-01-01 23:20 +0800，當時的提交 29a164b4」。"""
    commit = run(
        ["git", "-C", str(repo), "rev-parse", "--short=8", "HEAD"], cwd=repo, timeout=TIMEOUT_SECONDS, env=None
    ).stdout.strip()
    time = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %z")
    return f"{who}，{time}，當時的提交 {commit or '不明'}"
