"""確認回答的人由工具讀取，而且不會把 email 寫進規格。"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from answered_by import account, answer_record


def runner(url: str, cli: str | None, name: str = "王小明"):
    def run(command: list[str], *, cwd: Path, timeout: int, env: dict | None):
        text = {"remote": url, "user.name": name, "HEAD": "29a164b4"}
        if command[0] != "git":
            return subprocess.CompletedProcess(command, 0 if cli is not None else 1, cli or "", "")
        output = next((value for key, value in text.items() if key in command), "")
        return subprocess.CompletedProcess(command, 0 if output else 1, output + "\n", "")

    return run


@pytest.mark.parametrize(
    ("url", "output", "expected"),
    [
        ("https://github.com/a/b.git", "someone\n", "GitHub 帳號 someone"),
        ("git@gitlab.com:a/b.git", '{"id": 1, "username": "someone", "email": "x@y.z"}', "GitLab 帳號 someone"),
        ("https://dev.azure.com/a/b/_git/c", "someone@example.com\n", "Azure 帳號 someone"),
        ("https://github.com/a/b.git", None, "Git 設定的名字 王小明（未驗證）"),
        ("https://git.example.com/a/b.git", "someone", "Git 設定的名字 王小明（未驗證）"),
    ],
)
def test_account_comes_from_the_signed_in_tool(url: str, output: str | None, expected: str) -> None:
    assert account(Path("."), runner(url, output)) == expected


def test_unknown_person_and_email_names() -> None:
    assert account(Path("."), runner("", None, name="")) is None
    assert account(Path("."), runner("", None, name="a@b.c")) == "Git 設定的名字 a（未驗證）"


def test_record_has_time_and_commit() -> None:
    text = answer_record(Path("."), "GitHub 帳號 someone", runner("", None))
    assert re.fullmatch(
        r"GitHub 帳號 someone，\d{4}-\d\d-\d\d \d\d:\d\d [+-]\d{4}，當時的提交 29a164b4", text
    )
