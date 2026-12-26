"""保存協調代理對每個候選型別的決定：要測的依順序排入計畫，不測的必須有理由。"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from unit_test_plan import (
    PREVIEW,
    UNDECIDED,
    PlanError,
    classify,
    pending,
    preview,
    read_inventory,
    read_plan,
    write_plan,
    write_report,
)
from unit_test_worktree import WorktreeError


def current_head(repo: Path) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise PlanError(f"無法讀取目前的 Git 提交：{result.stderr.strip()[-1000:]}")
    return result.stdout.strip()


def resolve_name(types: dict[str, Any], value: str) -> str:
    matches = [
        name for name in types if value == name or name.rsplit(".", 1)[-1] == value
    ]
    if value in types:
        return value
    if not matches:
        raise PlanError(f"盤點清單沒有這個型別：{value}")
    if len(matches) > 1:
        raise PlanError(f"{value} 不只一個，請寫完整名稱：{'、'.join(matches)}")
    return matches[0]


def plan_tests(repo: Path, request: dict[str, Any]) -> dict[str, Any]:
    inventory = read_inventory(repo, current_head(repo))
    types = inventory["types"]
    targets = [resolve_name(types, value) for value in request["targets"]]
    skipped = {
        resolve_name(types, item["target_class"]): item["reason"].strip()
        for item in request["skipped"]
    }
    named = [*targets, *skipped]
    problems = []
    if len(named) != len(request["targets"]) + len(request["skipped"]) or len(
        named
    ) != len(set(named)):
        problems.append("同一個型別只能決定一次")
    problems += [f"不在這次的範圍：{n}" for n in named if not types[n]["in_scope"]]
    problems += [
        f"{types[n]['excluded']}：{n}" for n in targets if types[n]["unsupported"]
    ]
    problems += [f"略過必須寫理由：{n}" for n, reason in skipped.items() if not reason]
    problems += [
        f"工程師直接指定，不能略過：{n}" for n in skipped if types[n]["requested"]
    ]
    plan = read_plan(repo)
    states = classify(repo, inventory, plan)
    missing = [
        n
        for n in inventory["shown"]
        if n not in named and states[n].status == UNDECIDED
    ]
    if missing:
        rest = f"，另有 {len(missing) - PREVIEW} 個" if len(missing) > PREVIEW else ""
        problems.append(f"還有型別沒有決定：{'、'.join(missing[:PREVIEW])}{rest}")
    if problems:
        raise PlanError("；".join(problems[:PREVIEW]))

    last = max((entry["order"] for entry in plan.values()), default=0)
    for position, name in enumerate(targets, start=1):
        plan[name] = {
            "action": "test",
            "order": last + position,
            "source_sha256": types[name]["source_sha256"],
            "redo": types[name]["redo"] or types[name]["requested"],
            "starts": 0,
        }
    for name, reason in skipped.items():
        plan[name] = {
            "action": "skip",
            "order": 0,
            "source_sha256": types[name]["source_sha256"],
            "reason": reason,
        }
    write_plan(repo, plan)
    states = classify(repo, inventory, plan)
    return {
        "status": "planned",
        "remaining": preview(pending(states, plan)),
        # 盤點一次只列出一部分；大於 0 表示要再盤點一次。
        "undecided": sum(state.status == UNDECIDED for state in states.values()),
        "report": write_report(repo, inventory, plan, states),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    args = parser.parse_args()
    try:
        result = plan_tests(Path(args.repo).resolve(), json.load(sys.stdin))
    except (PlanError, WorktreeError, OSError) as exc:
        result = {"status": "planning-failed", "message": str(exc)}
    except Exception as exc:  # noqa: BLE001 - CLI 邊界需回傳結構化錯誤
        result = {"status": "internal-error", "message": str(exc)}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "planned" else 3


if __name__ == "__main__":
    raise SystemExit(main())
