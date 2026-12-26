"""核對候選測試有沒有涵蓋任務單的每條規則、可列舉的參數組合，以及物件的狀態。

任務單由協調代理產生，存在工作樹的 Git 目錄；子代理只能引用規則編號，不能修改內容。
這裡只能確認「有測到」，無法判斷預期值是否符合規格。
"""

from __future__ import annotations

from itertools import product
from math import prod
from typing import Any

from unit_test_records import (
    Brief,
    BriefRule,
    CheckedCombination,
    Combinations,
    DescribedRuleIssue,
    MissingCombination,
    MissingRule,
    RuleIssue,
    UncheckedCombination,
    ValidationRecord,
)

# 超過這個數量就不強制測完，改列入 PR 說明。
MAXIMUM_COMBINATIONS = 200
MAXIMUM_MISSING_LINES = 10


def brief_rules(brief: Brief | None) -> dict[str, BriefRule]:
    return {rule["id"]: rule for rule in brief["rules"]} if brief else {}


def rule_problems(
    brief: Brief | None, data: dict[str, Any]
) -> tuple[list[MissingRule], list[str]]:
    """回傳沒有測試也沒有說明的規則，以及任務單沒有的編號。"""
    if brief is None:
        return [], []
    rules = brief_rules(brief)
    tested = {rule_id for case in data["test_cases"] for rule_id in case.get("rule_ids", [])}
    explained = {issue["rule_id"] for issue in data.get("rule_issues", [])}
    missing: list[MissingRule] = [
        {"rule_id": rule_id, "rule": rule["rule"], "source": rule["source"]}
        for rule_id, rule in rules.items()
        if rule_id not in tested | explained
    ]
    # C-（組合）和 S-（物件狀態）是工具自行算出的項目，不在任務單內。
    unknown = sorted(
        (tested | {rule_id for rule_id in explained if not rule_id.startswith(("C-", "S-"))})
        - set(rules)
    )
    return missing, unknown


def described_issues(
    brief: Brief | None, data: dict[str, Any], combinations: Combinations | None
) -> list[DescribedRuleIssue]:
    """補上規則內容，讓工程師不必回頭查編號。"""
    rules = {rule_id: rule["rule"] for rule_id, rule in brief_rules(brief).items()}
    rules.update(
        {
            item["rule_id"]: f"{item['name']} 的全部{'狀態' if item['rule_id'].startswith('S-') else '組合'}"
            for item in (combinations["checked"] if combinations else [])
        }
    )
    return [
        {
            "rule_id": issue["rule_id"],
            "kind": issue["kind"],
            "reason": issue["reason"],
            "rule": rules.get(issue["rule_id"], ""),
        }
        for issue in data.get("rule_issues", [])
    ]


def rule_tests(
    brief: Brief | None, data: dict[str, Any], case_methods: dict[str, list[str]]
) -> dict[str, list[str]]:
    """每條規則對應到哪些實際執行過的測試方法。"""
    result: dict[str, list[str]] = {}
    for case in data["test_cases"] if brief else []:
        for rule_id in case.get("rule_ids", []):
            names = result.setdefault(rule_id, [])
            names += [name for name in case_methods[case["id"]] if name not in names]
    return result


def parameter_positions(method_types: list[str], wanted: list[str]) -> list[int] | None:
    """依序找出每個型別對應的參數；同一型別出現兩次時各對應一個參數。"""
    positions: list[int] = []
    for name in wanted:
        position = next(
            (
                index
                for index, value in enumerate(method_types)
                if value == name and index not in positions
            ),
            None,
        )
        if position is None:
            return None
        positions.append(position)
    return positions


def grouped(combinations: list[tuple[str, ...]]) -> list[str]:
    """把只有最後一項不同的組合合併成一行。"""
    groups: dict[tuple[str, ...], list[str]] = {}
    for values in combinations:
        groups.setdefault(values[:-1], []).append(values[-1])
    return [" × ".join((*prefix, "、".join(last))) for prefix, last in groups.items()]


def check_states(
    methods: list[dict[str, Any]], combined: set[int], explained: set[str]
) -> tuple[Combinations, list[MissingCombination]]:
    """核對每個方法收到的物件，enum 與 boolean 狀態是否每個值都出現過；不要求交叉組合。

    只有一個 enum 或 boolean 參數時也在這裡核對；`combined` 的方法已核對過參數組合。
    """
    if any(method.get("states", []) is None for method in methods):
        reason = "讀取物件狀態時無法編譯或執行候選測試"
        return {"checked": [], "unchecked": [{"rule_id": "S-00", "name": "物件狀態", "reason": reason}]}, []
    checked: list[CheckedCombination] = []
    missing: list[MissingCombination] = []
    # 編號依原始碼順序，補測試之後不會改變，才能在 rule_issues 引用。
    entries = [
        (index, method, name)
        for index, method in enumerate(methods)
        for name in method.get("objects", [])
    ]
    for number, (index, method, target) in enumerate(entries, start=1):
        seen: dict[str, set[str]] = {}
        constants: dict[str, list[str]] = {}
        for state in method["states"]:
            if state["object"] != target or (not state["property"] and index in combined):
                continue
            seen.setdefault(state["property"], set()).add(state["value"])
            constants[state["property"]] = state["constants"]
        if not seen:
            continue
        rule_id = f"S-{number:02d}"
        name = f"{method['method']} 的 {target}"
        total = sum(map(len, constants.values()))
        lines = []
        for property_name, values in constants.items():
            untested = [value for value in values if value not in seen[property_name]]
            if untested:
                lines.append(" = ".join(filter(None, (property_name, "、".join(untested)))))
        covered = sum(map(len, seen.values()))
        checked.append({"rule_id": rule_id, "name": name, "total": total, "covered": covered})
        if lines and rule_id not in explained:
            missing.append(missing_item(rule_id, name, total, total - covered, lines))
    return {"checked": checked, "unchecked": []}, missing


def missing_item(
    rule_id: str, name: str, total: int, count: int, lines: list[str]
) -> MissingCombination:
    item: MissingCombination = {
        "rule_id": rule_id,
        "name": name,
        "total": total,
        "missing_count": count,
        "missing": lines[:MAXIMUM_MISSING_LINES],
    }
    if len(lines) > MAXIMUM_MISSING_LINES:
        item["omitted_lines"] = len(lines) - MAXIMUM_MISSING_LINES
    return item


def check_combinations(
    brief: Brief | None, methods: list[dict[str, Any]], issues: list[RuleIssue]
) -> tuple[Combinations, list[MissingCombination]]:
    """比對應有與實際執行過的組合和物件狀態，回傳紀錄與必須補測的項目。

    任務單有指定組合時以任務單為準；其餘方法有兩個以上 enum 或 boolean 參數時自動核對。
    """
    requirements: list[tuple[str, str, list[tuple[dict[str, Any], list[int]]]]] = []
    unchecked: list[UncheckedCombination] = []
    handled: set[int] = set()
    for rule_id, rule in brief_rules(brief).items():
        wanted = rule["combinations"]
        if not wanted:
            continue
        name = " × ".join(item.rsplit(".", 1)[-1] for item in wanted)
        matches = []
        for index, method in enumerate(methods):
            positions = parameter_positions(method["types"], wanted)
            if positions is not None:
                matches.append((method, positions))
                handled.add(index)
        if matches:
            requirements.append((rule_id, name, matches))
        else:
            unchecked.append(
                {"rule_id": rule_id, "name": name, "reason": "受測類別沒有方法直接以這些型別當參數"}
            )
    automatic = [
        (index, method) for index, method in enumerate(methods) if len(method["types"]) > 1
    ]
    for number, (index, method) in enumerate(automatic, start=1):
        if index not in handled:
            name = f"{method['method']}({', '.join(method['parameters'])})"
            requirements.append(
                (f"C-{number:02d}", name, [(method, list(range(len(method["types"]))))])
            )

    explained = {issue["rule_id"] for issue in issues}
    checked: list[CheckedCombination] = []
    missing: list[MissingCombination] = []
    for rule_id, name, matches in requirements:
        first, positions = matches[0]
        constants = [first["constants"][position] for position in positions]
        total = prod(len(values) for values in constants)
        if total > MAXIMUM_COMBINATIONS:
            unchecked.append(
                {
                    "rule_id": rule_id,
                    "name": name,
                    "reason": f"共 {total} 組，超過 {MAXIMUM_COMBINATIONS} 組，沒有強制測完",
                }
            )
            continue
        observed = {
            tuple(values[position] for position in places)
            for method, places in matches
            for values in method["observed"]
        }
        untested = [values for values in product(*constants) if values not in observed]
        checked.append(
            {"rule_id": rule_id, "name": name, "total": total, "covered": total - len(untested)}
        )
        if untested and rule_id not in explained:
            missing.append(missing_item(rule_id, name, total, len(untested), grouped(untested)))
    combined = handled | {index for index, _ in automatic}
    states, missing_states = check_states(methods, combined, explained)
    return {
        "checked": checked + states["checked"],
        "unchecked": unchecked + states["unchecked"],
    }, missing + missing_states


def expected_changes(validations: list[ValidationRecord]) -> list[dict[str, str]]:
    """找出測試失敗後，AI 改掉預期結果的案例；可能是修正筆誤，也可能是迎合程式。"""
    changes: dict[str, dict[str, str]] = {}
    for previous, current in zip(validations, validations[1:], strict=False):
        if previous["status"] != "test-failed":
            continue
        for case_id, before in previous["expected"].items():
            after = current["expected"].get(case_id, before)
            if before.split() != after.split():
                changes.setdefault(case_id, {"id": case_id, "before": before})["after"] = after
    return [item for item in changes.values() if item["before"].split() != item["after"].split()]
