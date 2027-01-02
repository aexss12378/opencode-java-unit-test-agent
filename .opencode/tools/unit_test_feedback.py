"""把驗證結果縮減成代理修正測試真正需要的內容。

完整結果與原始輸出另存在工作樹的 Git 目錄，不放進給代理的回傳。
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from unit_test_records import ValidationResult

MODE_VARIABLE = "UNIT_TEST_FEEDBACK"
CONCISE = "concise"
FULL = "full"

MAXIMUM_ITEMS = 10
MAXIMUM_FAILURES = 5
MAXIMUM_DETAIL_LINES = 6
MESSAGE_LIMIT = 800
OUTPUT_LIMIT = 500
SNIPPET_LIMIT = 200

MAVEN_NOISE = re.compile(
    r"COMPILATION ERROR|To see the full stack trace|Re-run Maven|For more information about"
    r"|After correcting the problems|\[Help \d+\]\s*http|See .* for the individual test results"
    r"|See dump files|-> \[Help \d+\]$"
)
STACK_FRAME = re.compile(r"\s*at\s+[\w$.]+\(|\s*\.\.\.\s*\(?\d+ (remaining|more)")
LOAD_ORDER_HINT = (
    "類別的靜態初始化失敗，結果可能和載入順序有關。正式執行時通常先用到受測類別，"
    "所以先讓受測類別在測試碰到其他類別之前載入（例如在 @BeforeAll 先呼叫它），再重新驗證；"
    "試過仍失敗才能回報 blocked。"
)
OUTPUT_NOISE = re.compile(
    r"WARNING: (A Java agent|If a serviceability|Dynamic loading of agents)"
    r"|Mockito is currently self-attaching|Picked up _?JAVA_|OpenJDK .* warning: Sharing"
)


class FeedbackError(RuntimeError):
    """可安全回傳給代理的回饋設定錯誤。"""


def feedback_mode() -> str:
    mode = os.environ.get(MODE_VARIABLE, "").strip() or CONCISE
    if mode not in (CONCISE, FULL):
        raise FeedbackError(f"{MODE_VARIABLE} 只能是 {CONCISE} 或 {FULL}：{mode}")
    return mode


def shorten(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return f"{text[:limit]}…（省略 {len(text) - limit} 字）"


def shorten_output(text: str) -> str:
    """程式輸出最接近失敗原因的通常在最後，因此保留結尾。"""
    text = "\n".join(
        line for line in text.splitlines() if line.strip() and not OUTPUT_NOISE.search(line)
    )
    if len(text) <= OUTPUT_LIMIT:
        return text
    return f"（省略前面 {len(text) - OUTPUT_LIMIT} 字）…{text[-OUTPUT_LIMIT:]}"


def concise_maven_errors(raw: str, worktree: Path) -> str:
    """Maven 會把同一個編譯錯誤印兩次，只有第二次附細節；合併後保留每個錯誤一次。"""
    entries: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in raw.splitlines():
        content = re.sub(r"^(?:\[ERROR\] ?)+", "", line).replace(f"{worktree}/", "")
        if not content.strip():
            continue
        if content.strip().startswith("-> [Help"):
            continue
        content = re.sub(r"\s*-> \[Help \d+\]$", "", content).rstrip()
        if MAVEN_NOISE.search(content):
            continue
        if content[0].isspace() and current is not None:
            detail = content.strip()
            if detail not in current and detail not in entries:
                current.append(detail)
        else:
            current = entries.setdefault(content.strip(), [])
    if any(".java:[" in header for header in entries):
        entries = {
            header: details
            for header, details in entries.items()
            if not re.match(r"Failed to execute goal .*Compilation failure", header)
        }
    if not entries:
        return shorten(raw, MESSAGE_LIMIT)

    lines = []
    for header, details in list(entries.items())[:MAXIMUM_ITEMS]:
        lines.append(shorten(header, MESSAGE_LIMIT))
        lines += [f"  {shorten(detail, SNIPPET_LIMIT)}" for detail in details[:MAXIMUM_DETAIL_LINES]]
        if len(details) > MAXIMUM_DETAIL_LINES:
            lines.append(f"  （省略 {len(details) - MAXIMUM_DETAIL_LINES} 行細節）")
    if len(entries) > MAXIMUM_ITEMS:
        lines.append(f"（另有 {len(entries) - MAXIMUM_ITEMS} 個錯誤未列出）")
    return "\n".join(lines)


def concise_failures(failures: list[dict[str, Any]]) -> dict[str, Any]:
    causes: dict[tuple[Any, ...], dict[str, Any]] = {}
    for failure in failures:
        message = "\n".join(
            line
            for line in (failure["message"] or "").splitlines()
            if line.strip() and not STACK_FRAME.match(line)
        )
        # 錯在受測類別同一行、訊息也相同時，視為同一個原因。
        location = failure.get("target_source") or failure["test_source"]
        key = (failure["kind"], failure.get("exception"), message, location)
        if key in causes:
            causes[key]["same_cause_tests"].append(failure["test"])
            continue
        item: dict[str, Any] = {"test": failure["test"], "kind": failure["kind"]}
        if failure.get("exception"):
            item["exception"] = failure["exception"]
        item["message"] = shorten(message, MESSAGE_LIMIT) or None
        for name in ("test_source", "target_source"):
            if failure.get(name):
                item[name] = failure[name]
        if failure.get("cause"):
            cause = failure["cause"]
            item["cause"] = {**cause, "exception": shorten(cause["exception"], MESSAGE_LIMIT)}
        for name in ("system_out", "system_err"):
            output = shorten_output(failure.get(name, ""))
            if output:
                item[name] = output
        item["same_cause_tests"] = []
        causes[key] = item

    items = list(causes.values())
    for item in items:
        same = item["same_cause_tests"]
        if not same:
            del item["same_cause_tests"]
        elif len(same) > MAXIMUM_ITEMS:
            item["same_cause_tests"] = [
                *same[:MAXIMUM_ITEMS],
                f"（另有 {len(same) - MAXIMUM_ITEMS} 個）",
            ]
    result: dict[str, Any] = {"failures": items[:MAXIMUM_FAILURES]}
    if any(
        item.get("exception") == "java.lang.ExceptionInInitializerError"
        or (item["message"] or "").startswith("Could not initialize class")
        for item in items
    ):
        result["hint"] = LOAD_ORDER_HINT
    if len(items) > MAXIMUM_FAILURES:
        result["omitted_causes"] = len(items) - MAXIMUM_FAILURES
    return result


def concise_result(result: ValidationResult, worktree: Path) -> dict[str, Any]:
    concise: dict[str, Any] = {"status": result["status"], "message": result["message"]}
    if "maven_errors" in result:
        concise["maven_errors"] = concise_maven_errors(result["maven_errors"], worktree)
    elif result.get("maven_output"):
        concise["maven_output"] = shorten_output(result["maven_output"])
    if "surefire_failures" in result:
        concise["surefire_failures"] = concise_failures(
            result["surefire_failures"]["failures"]
        )
    diagnostics: dict[str, Sequence[object]] = {
        "lint_violations": result.get("lint_violations", []),
        "mutation_survivors": result.get("mutation_survivors", []),
        "missing_test_cases": result.get("missing_test_cases", []),
        "missing_rules": result.get("missing_rules", []),
        "unknown_rule_ids": result.get("unknown_rule_ids", []),
        "missing_combinations": result.get("missing_combinations", []),
        "removed_test_cases": result.get("removed_test_cases", []),
        "unexpected_files": result.get("unexpected_files", []),
    }
    for name, found in diagnostics.items():
        if not found:
            continue
        items = [
            {
                key: shorten(value, SNIPPET_LIMIT) if isinstance(value, str) else value
                for key, value in item.items()
            }
            if isinstance(item, dict)
            else item
            for item in found
        ]
        # 每項都要補測或說明理由才能提交，漏列會讓人多花驗證次數；其他清單可能是大量重複的雜訊。
        if name not in ("lint_violations", "unexpected_files"):
            concise[name] = items
            continue
        concise[name] = items[:MAXIMUM_ITEMS]
        if len(items) > MAXIMUM_ITEMS:
            concise[f"omitted_{name}"] = len(items) - MAXIMUM_ITEMS

    # 只有實際使用的 JDK 和專案宣告的版本不同時才有註記。
    validated = result.get("validation")
    if validated and "note" in validated["java"]:
        concise["java_note"] = validated["java"]["note"]
    validation: dict[str, Any] = {}
    coverage = validated.get("coverage") if validated else None
    # 通過時只需要知道通過；行號只在需要補覆蓋率時才有用。
    if coverage is not None and not coverage["passed"]:
        validation["coverage"] = {
            "percent": coverage["percent"],
            "minimum_percent": coverage["minimum_percent"],
            "missed_lines": coverage["missed_lines"],
        }
    mutation = validated.get("mutation") if validated else None
    if mutation is not None and mutation["survived"]:
        validation["mutation"] = {"total": mutation["total"], "survived": mutation["survived"]}
    if validation:
        concise["validation"] = validation
    if "attempts" in result:
        concise["attempts"] = result["attempts"]
    return concise
