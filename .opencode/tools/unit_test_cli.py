# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "mcp==2.4.1",
#   "tree-sitter==0.26.1",
#   "tree-sitter-java==0.23.5",
# ]
# ///
"""不載入 MCP 與 hook 的環境（例如 claude.ai 的專案討論串）用一般指令執行同一套工具。

- `run <工具>`：協調用的工具，參數從標準輸入讀 JSON，格式檢查和 MCP 相同。
- `round <worktree>`：子代理只能讀寫檔案，不能執行指令。它把請求寫成檔案後結束回合，
  由這個指令代為執行驗證或提交，再把結果寫回檔案。
- `ask`、`answer`：沒有表單時，先登記規格問題，等本人在討論串回答後再寫進規格。
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, cast

from maven_layout import candidate_file, find_module
from mcp.server.mcpserver.exceptions import ToolError
from mcp_backend import project_root
from submit_unit_test import git
from unit_test_brief import read_brief
from unit_test_mcp import Question, server
from unit_test_spec import (
    OWN_ANSWER,
    SpecQuestion,
    choices,
    question_problems,
    question_text,
    save_answer,
)
from unit_test_worktree import WorktreeError, git_directory, resolve_worktree
from validate_unit_test import RequestError

COORDINATION_TOOLS = (
    "rank_unit_test_targets",
    "plan_unit_tests",
    "read_unit_test_specs",
    "prepare_unit_test_workspaces",
    "review_unit_test_survivors",
    "publish_unit_test",
)
MIRROR = "https://maven-central.storage-download.googleapis.com/maven2"
MIRROR_SETTINGS = f"""<settings>
  <mirrors>
    <mirror>
      <id>google-maven-central</id>
      <mirrorOf>central</mirrorOf>
      <url>{MIRROR}</url>
    </mirror>
  </mirrors>
</settings>
"""
GUIDE = """# 用檔案代替工具

這次沒有 `mcp__unit-test__*` 工具。其他規則照你的系統提示詞，只有呼叫工具的方式改成讀寫檔案。
檔案都在 `{folder}/`，除了下列請求檔和唯一測試檔，不得修改其他檔案。

| 原本的工具 | 改成 |
|---|---|
| `read_unit_test_brief` | 依序讀 `brief-1.json` 到 `brief-{batches}.json`；每讀一批就先寫完那批的案例 |
| `read_unit_test_context` | 讀 `context.txt`；要補讀被省略的內容時，把需要的一次列完，寫 `context.json`：`{{"omitted": ["類別全名", "類別全名#方法名稱"]}}` |
| `validate_unit_test` | 寫 `validate.json`：`{{"test_cases": [...], "rule_issues": []}}` |
| `submit_unit_test` | 寫 `submit.json`：`{{"outcome": "passed", "decisions": [], "rules": [], "assumptions": [], "untested": [], "blocked_reason": null, "survivors": []}}` |

- 參數和原本的工具相同，但不用寫 `target_class` 和 `worktree`。
- `test_cases` 每項的欄位：`id`、`scenario`、`expected`、`evidence`、`rule_ids`。`rule_issues` 每項的欄位：`rule_id`、`kind`（`incorrect` 或 `cannot-test`）、`reason`。
- `submit.json` 的 `tests` 只填 Java 測試方法名稱，例如 `rejectsOneCentOverLimit`，不填 `UT-001` 這種編號。任務單已有的規則不要再列進 `rules` 或 `assumptions`。
- `reason`、`behavior`、`rule` 與 `summary` 每項最多 200 個字元；`reason` 至少 10 個。
- 一次只寫一個請求檔。寫好後立刻結束回合，只回覆「等待結果」；協調代理會執行，再請你讀 `response.json`。
- 重新驗證時，用 Edit 改測試檔和 `validate.json` 有變的部分就好，不必整份重寫；沒有任何變更時不會重新執行。
"""


class ExchangeError(RuntimeError):
    """請求檔有問題，要請子代理修正。"""


def exchange_folder(worktree: Path) -> Path:
    """放在工作樹旁邊，不會進入提交，也不算工作樹的變更。"""
    return worktree.with_name(f"{worktree.name}.files")


def use_cloud_mirror() -> None:
    """Maven Central 常對雲端的共用 IP 限流；使用者自己有 Maven 設定時不動。"""
    if os.environ.get("CLAUDE_CODE_REMOTE") != "true":
        return
    settings = Path.home() / ".m2/settings.xml"
    if not settings.exists():
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(MIRROR_SETTINGS, encoding="utf-8")
    os.environ.setdefault("MVNW_REPOURL", MIRROR)


def call(tool: str, arguments: dict[str, Any]) -> str:
    result: Any = asyncio.run(server.call_tool(tool, arguments))
    [content] = result.content
    return str(content.text)


def call_json(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    result = json.loads(call(tool, arguments))
    if not isinstance(result, dict):
        raise RequestError(f"{tool} 沒有回傳物件")
    return result


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")


def write_packet(repo: Path, relative: str, target_class: str) -> str:
    """把任務單和程式內容寫成檔案，回傳派工用的提示詞。退回重做時會覆寫成新的內容。"""
    folder = exchange_folder(resolve_worktree(repo, relative))
    folder.mkdir(exist_ok=True)
    target = {"target_class": target_class, "worktree": relative}
    number = batches = 1
    while number <= batches:
        brief = call_json("read_unit_test_brief", {**target, "batch": number})
        if brief["status"] != "brief":
            raise RequestError(str(brief.get("message", brief["status"])))
        batches = brief["batches"]
        write_json(folder / f"brief-{number}.json", brief)
        number += 1
    (folder / "context.txt").write_text(call("read_unit_test_context", target), encoding="utf-8")
    location = folder.relative_to(repo).as_posix()
    (folder / "guide.md").write_text(
        GUIDE.format(folder=location, batches=batches), encoding="utf-8"
    )
    return (
        f"target_class: {target_class}\nworktree: {relative}\n"
        f"這次沒有 MCP 工具。先讀 {location}/guide.md，照它用檔案代替工具。"
    )


def run_tool(repo: Path, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    result = call_json(tool, arguments)
    if tool == "prepare_unit_test_workspaces":
        for item in result.get("worktrees", []):
            item["prompt"] = write_packet(repo, item["worktree"], item["target_class"])
    return result


def modified(path: Path) -> int:
    return path.stat().st_mtime_ns if path.is_file() else 0


def requested(folder: Path, test: Path) -> tuple[str, Path] | None:
    """回傳上次結果之後最新的請求。只改測試檔、沒改 validate.json，也算要重新驗證。"""
    validate = folder / "validate.json"
    requests = [
        (modified(folder / "context.json"), "read_unit_test_context", folder / "context.json"),
        (modified(folder / "submit.json"), "submit_unit_test", folder / "submit.json"),
    ]
    if validate.is_file():
        requests.append((max(modified(validate), modified(test)), "validate_unit_test", validate))
    time, tool, path = max(requests)
    return (tool, path) if time > modified(folder / "response.json") else None


def read_request(path: Path) -> dict[str, Any]:
    try:
        request = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ExchangeError(f"{path.name} 不是有效的 JSON：{exc}") from exc
    if not isinstance(request, dict):
        raise ExchangeError(f"{path.name} 最外層必須是物件")
    return request


def run_round(repo: Path, relative: str) -> dict[str, Any]:
    worktree = resolve_worktree(repo, relative)
    folder = exchange_folder(worktree)
    brief = read_brief(worktree)
    if brief is None or not folder.is_dir():
        raise RequestError("這個工作樹沒有任務單或交換檔案，請先用 prepare_unit_test_workspaces 準備")
    # 子代理沒有 hook 限制寫入位置，所以每一輪都確認主專案沒有被改到。
    if changed := git(repo, "status", "--porcelain=v1", "--untracked-files=all"):
        return {
            "status": "unexpected-file-changes",
            "next": "stop",
            "message": f"主專案出現不該有的變更，停止並請工程師確認：{changed[:1_000]}",
        }

    name = brief["target_class"]
    test = worktree / candidate_file(find_module(worktree, name), name)
    response = folder / "response.json"
    reply = f"先讀 {response.relative_to(repo).as_posix()}，再照 guide.md 繼續。"
    found = requested(folder, test)
    if found is None:
        return {
            "status": "no-request",
            "next": "continue",
            "prompt": "沒有新的請求檔，測試檔也沒有改變。請照 guide.md 完成下一步，寫好請求檔再結束回合。",
        }
    tool, path = found
    try:
        request = {**read_request(path), "target_class": name, "worktree": relative}
        omitted = request.get("omitted")
        if tool == "read_unit_test_context" and isinstance(omitted, list):
            # 每補讀一次就要多一個回合，所以檔案方式可以一次列出多項。
            text = "\n\n".join(call(tool, {**request, "omitted": item}) for item in omitted)
        else:
            text = call(tool, request)
    except (ExchangeError, ToolError) as exc:
        write_json(response, {"status": "invalid-request", "file": path.name, "message": str(exc)})
        return {"status": "invalid-request", "next": "continue", "prompt": reply}

    if tool == "read_unit_test_context":
        path.unlink()
        write_json(response, {"status": "context", "context": text})
        return {"status": "context", "next": "continue", "prompt": reply}
    response.write_text(text, encoding="utf-8")
    result = json.loads(text)
    status = str(result["status"])
    done = status in ("test-committed", "blocked-recorded")
    # 說明寫錯時只要修改同一份；其他情況都要回到驗證，或這個類別已經交出結果。
    if tool == "submit_unit_test" and status != "invalid-report":
        path.unlink()
    if status == "validation-required" and (folder / "validate.json").is_file():
        (folder / "validate.json").touch()
    if done:
        (folder / "validate.json").unlink(missing_ok=True)
        return {"status": status, "next": "done", "message": result.get("message", "")}
    return {
        "status": status,
        "next": "continue",
        "attempts": result.get("attempts"),
        "prompt": reply,
    }


def question_file(repo: Path, number: str) -> Path:
    return git_directory(repo) / "opencode-spec-questions" / f"{number}.json"


def ask(repo: Path, request: dict[str, Any]) -> dict[str, Any]:
    """檢查題目並存起來；回答時用的是這份，AI 事後改不了題目或選項。"""
    question = cast(SpecQuestion, Question.model_validate(request).model_dump())
    if problems := question_problems(repo, question):
        raise RequestError(f"題目有誤，還不能問：{'；'.join(problems)}")
    text = json.dumps(question, ensure_ascii=False, sort_keys=True)
    number = hashlib.sha256(text.encode()).hexdigest()[:8]
    path = question_file(repo, number)
    path.parent.mkdir(exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return {
        "status": "waiting-for-answer",
        "question": number,
        "text": question_text(question, 0).replace("（最後一題）", ""),
        "choices": dict(enumerate(choices(question), start=1)),
    }


def answer(repo: Path, number: str, choice: int, own: str, message: str) -> dict[str, Any]:
    if not re.fullmatch(r"cmsg_[A-Za-z0-9]+", message):
        raise RequestError("message 必須是本人回答的那則訊息編號，例如 cmsg_01Abc")
    path = question_file(repo, number)
    if not re.fullmatch(r"[0-9a-f]{8}", number) or not path.is_file():
        raise RequestError(f"沒有等待回答的題目：{number}")
    question = cast(SpecQuestion, json.loads(path.read_text(encoding="utf-8")))
    # 等回答的期間程式或規格可能改過。
    if problems := question_problems(repo, question):
        raise RequestError(f"題目已經過時，請重新提問：{'；'.join(problems)}")
    options = choices(question)
    if not 1 <= choice <= len(options):
        raise RequestError(f"choice 必須是 1 到 {len(options)}")
    if own and options[choice - 1] != OWN_ANSWER:
        raise RequestError(f"只有選「{OWN_ANSWER}」才能填 own")
    result = save_answer(repo, question, options[choice - 1], own, message)
    if result["status"] != "own-answer-empty":
        path.unlink()
    return dict(result)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run").add_argument("tool", choices=COORDINATION_TOOLS)
    commands.add_parser("round").add_argument("worktree")
    commands.add_parser("packet").add_argument("worktree")
    commands.add_parser("ask")
    reply = commands.add_parser("answer")
    reply.add_argument("question")
    reply.add_argument("--choice", type=int, required=True)
    reply.add_argument("--own", default="", help="本人自己寫的結果，照抄原文")
    reply.add_argument("--message", required=True, help="本人回答的那則訊息編號")
    args = parser.parse_args()
    repo = project_root()
    use_cloud_mirror()
    try:
        if args.command == "run":
            result = run_tool(repo, args.tool, json.loads(sys.stdin.read() or "{}"))
        elif args.command == "round":
            result = run_round(repo, args.worktree)
        elif args.command == "ask":
            result = ask(repo, json.loads(sys.stdin.read() or "{}"))
        elif args.command == "answer":
            result = answer(repo, args.question, args.choice, args.own, args.message)
        else:
            brief = read_brief(resolve_worktree(repo, args.worktree))
            if brief is None:
                raise RequestError("這個工作樹沒有任務單")
            result = {"prompt": write_packet(repo, args.worktree, brief["target_class"])}
    except (RequestError, WorktreeError, ToolError, OSError, ValueError) as exc:
        result = {"status": "failed", "next": "stop", "message": str(exc)}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("next") != "stop" else 3


if __name__ == "__main__":
    raise SystemExit(main())
