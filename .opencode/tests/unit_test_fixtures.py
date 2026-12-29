"""測試共用：不經過盤點與模型，直接把型別排進計畫並產生任務單。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from plan_unit_tests import plan_tests
from read_unit_test_specs import read_part, specification_files
from unit_test_plan import write_inventory
from probe_build import RECORD_NAME
from unit_test_worktree import content_hash, write_record


def inventory_item(repo: Path, name: str, **changes: Any) -> dict[str, Any]:
    source = repo.joinpath("src/main/java", *name.split(".")).with_suffix(".java")
    return {
        "source_sha256": content_hash(source),
        "signals": "判斷 1",
        "excluded": None,
        "unsupported": False,
        "has_test": False,
        "test_branch": None,
        "in_scope": True,
        "requested": False,
        "redo": False,
        **changes,
    }


def save_inventory(repo: Path, types: dict[str, dict[str, Any]]) -> None:
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    shown = [name for name, item in types.items() if not item["excluded"]]
    write_inventory(repo, {"head": head, "types": types, "shown": shown})


def plan_classes(repo: Path, *names: str) -> None:
    save_inventory(repo, {name: inventory_item(repo, name) for name in names})
    plan_tests(repo, {"targets": list(names), "skipped": []})


def source_path(name: str) -> str:
    return f"src/main/java/{name.replace('.', '/')}.java"


def brief(name: str, *, count: int = 1, **changes: Any) -> dict[str, Any]:
    """每條規則都指到受測類別的 run 方法。"""
    return {
        "specs": [],
        "rules": [
            {"rule": f"規則 {number}", "source": f"{source_path(name)}#run"}
            for number in range(1, count + 1)
        ],
        "unclear": [],
        **changes,
    }


def workspace_targets(*names: str) -> dict[str, Any]:
    return {
        "targets": [{"target_class": name, "brief": brief(name)} for name in names],
        "unused_specs": [],
    }


def account_for_specs(repo: Path, targets: list[dict[str, Any]]) -> list[dict[str, str]]:
    """讀完全部規格，並替沒有規則引用的檔案補上說明。"""
    number, total = 1, 1
    while number <= total:
        total = read_part(repo, number)["parts"]
        number += 1
    cited = {
        rule["source"].partition(":")[0] for item in targets for rule in item["brief"]["rules"]
    }
    return [
        {"path": path, "reason": "測試用專案，和這批型別無關"}
        for path in specification_files(repo)[0]
        if path not in cited
    ]


def add_upstream(repo: Path) -> None:
    """讓目前分支有 upstream；準備工具會先確認 PR 有地方可以開。"""
    branch = subprocess.run(
        ["git", "-C", str(repo), "branch", "--show-current"], check=True, capture_output=True, text=True
    ).stdout.strip()
    # 只用 config：同一個專案重複呼叫也不會失敗。
    for arguments in (
        ["config", "remote.origin.url", str(repo)],
        ["config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*"],
        ["config", f"branch.{branch}.remote", "origin"],
        ["config", f"branch.{branch}.merge", f"refs/heads/{branch}"],
    ):
        subprocess.run(["git", "-C", str(repo), *arguments], check=True)


def skip_probe(repo: Path) -> None:
    """當作這個提交已經試跑過建置；使用假 Maven 的測試不需要真的建置。"""
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    write_record(repo / ".git" / RECORD_NAME, {"commit": head, "modules": ["."]})
