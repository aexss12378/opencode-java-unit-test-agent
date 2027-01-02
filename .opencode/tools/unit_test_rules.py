"""核對候選測試有沒有涵蓋任務單的每條規則、可列舉的參數組合，以及物件的狀態。

任務單由協調代理產生，存在工作樹的 Git 目錄；子代理只能引用規則編號，不能修改內容。
這裡只能確認「有測到」，無法判斷預期值是否符合規格。
"""

from __future__ import annotations

import re
from hashlib import sha256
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
    explained = combinations.get("explained", {}) if combinations else {}
    rules.update(explained)
    return [
        {
            "rule_id": issue["rule_id"],
            "kind": issue["kind"],
            "reason": issue["reason"],
            "rule": rules.get(issue["rule_id"], ""),
        }
        for issue in data.get("rule_issues", [])
        # 補測之後就不再缺的組合或物件狀態，先前的說明已經不適用。
        if not issue["rule_id"].startswith(("C-", "S-")) or issue["rule_id"] in explained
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
    """把只差一個參數的組合合併成一行；選行數最少的參數合併，需要寫的說明也最少。"""
    choices: list[list[str]] = []
    for position in reversed(range(len(combinations[0]) if combinations else 0)):
        groups: dict[tuple[str, ...], list[str]] = {}
        for values in combinations:
            others = values[:position] + values[position + 1 :]
            groups.setdefault(others, []).append(values[position])
        choices.append(
            [
                " × ".join((*others[:position], "、".join(merged), *others[position:]))
                for others, merged in groups.items()
            ]
        )
    return min(choices, key=len, default=[])


def dotted(*parts: str) -> str:
    return ".".join(filter(None, parts))


def signature(method: dict[str, Any]) -> str:
    """寫出行號和全部參數；只寫方法名稱時，同名方法會分不出要補測哪一個。"""
    parameters = [name for name in method.get("objects", method["parameters"]) if name != "this"]
    return f"第 {method['line']} 行 {method['method']}({', '.join(parameters)})"


def together(keys: list[tuple[str, str]], states: dict[tuple[str, str], str]) -> str:
    """一起變動的狀態寫在同一項；只寫一個的話，補完它才會輪到下一個，每個都多花一次驗證。

    有欄位可寫時省略 isXxx()，它多半是由那些欄位算出來的。
    """
    names: dict[str, list[str]] = {}
    for key in [key for key in keys if not key[1].endswith("()")] or keys:
        if key in states:
            names.setdefault(states[key], []).append(key[1])
    return "，".join(
        f"{'、'.join(found)} = {value}" if found != [""] else value for value, found in names.items()
    )


def missing_outcomes(method: dict[str, Any], skip_parameters: bool) -> dict[str, list[str]]:
    """每種狀態都要和方法出現過的每種結果一起出現過，回傳各物件還缺的項目。

    例如限閱書只在被拒絕的案例出現過，就不知道該成功時對不對。有些狀態本來就不可能得到某種結果，
    所以也接受對照：結果出現過的每種情況，都有另一次呼叫只差這個狀態，實際得到別的結果。
    """
    objects = method.get("objects", [])
    if objects == ["this"] and re.match(r"(is|has)[A-Z]", method["method"]):
        return {}  # 方法本身就是在回報狀態。
    # 每次呼叫的結果、enum 與 boolean 狀態、所有欄位內容的摘要。
    calls: list[tuple[str, dict[tuple[str, str], str], dict[str, str]]] = [
        (
            call["outcome"],
            {
                (target, name): value
                for target, name, value in call["states"]
                if name or not skip_parameters
            },
            dict(zip(call["details"][::2], call["details"][1::2], strict=True)),
        )
        for call in method.get("calls") or []
    ]
    outcomes = sorted({outcome for outcome, _, _ in calls})
    # 同一個物件裡永遠一起變動的狀態是同一件事，例如 type 欄位和 isRegular()，只核對一次；優先顯示欄位。
    # 不同物件碰巧一起變動時要分開，否則會看不出其中一個沒有單獨測過。
    groups: dict[tuple[str, frozenset[frozenset[int]]], list[tuple[str, str]]] = {}
    for key in sorted({key for _, states, _ in calls for key in states}, key=lambda key: (key[1].endswith("()"), key)):
        members: dict[str | None, set[int]] = {}
        for index, (_, states, _) in enumerate(calls):
            members.setdefault(states.get(key), set()).add(index)
        groups.setdefault((key[0], frozenset(map(frozenset, members.values()))), []).append(key)

    missing: dict[str, list[str]] = {}
    # 直接回傳這些狀態的 getter，不可能在某個值時得到另一個值；碰巧一起變動的其他狀態仍要核對。
    echoes = {("this", name) for name in method.get("echoes", [])}
    for same in groups.values():
        candidates = [key for key in same if key not in echoes]
        if not candidates:
            continue
        key = candidates[0]
        values = sorted({states[key] for _, states, _ in calls if key in states})
        if len(values) < 2:
            continue
        # isXxx() 是由所屬物件的欄位算出來的，換狀態時那些欄位一定會跟著變。
        owners = [
            dotted(target, name.rpartition(".")[0] if name.endswith("()") else name)
            for target, name in same
            if name.endswith("()") == key[1].endswith("()")
        ]

        def rest(details: dict[str, str], owners: list[str] = owners) -> frozenset[tuple[str, str]]:
            return frozenset(
                item
                for item in details.items()
                if not any(item[0] == owner or item[0].startswith(owner + ".") for owner in owners)
            )

        def situation(
            states: dict[tuple[str, str], str], same: list[tuple[str, str]] = same
        ) -> frozenset[tuple[tuple[str, str], str]]:
            return frozenset(item for item in states.items() if item[0] not in same)

        for value in values:
            mine = [call for call in calls if call[1].get(key) == value]
            seen = {outcome for outcome, _, _ in mine}
            contrasts = {rest(details) for _, _, details in mine}
            for outcome in outcomes:
                if outcome in seen:
                    continue
                others = [call for call in calls if call[0] == outcome]
                contrasted = {
                    situation(states) for _, states, details in others if rest(details) in contrasts
                }
                if any(situation(states) not in contrasted for _, states, _ in others):
                    subject = together(candidates, mine[0][1])
                    missing.setdefault(key[0], []).append(f"{subject} 時沒有出現過「{outcome}」")
    return missing


def check_states(
    methods: list[dict[str, Any]], combined: set[int], explained: set[str]
) -> tuple[Combinations, list[MissingCombination]]:
    """核對每個方法收到的物件，enum 與 boolean 狀態是否每個值都出現過，並和每種結果一起出現過。

    只有一個 enum 或 boolean 參數時也在這裡核對；`combined` 的方法已核對過參數組合。
    """
    if any(method.get("states", []) is None for method in methods):
        reason = "讀取物件狀態時候選測試無法編譯、沒有通過或逾時"
        name = "物件狀態與各狀態的結果"
        return {"checked": [], "unchecked": [{"rule_id": "S-00", "name": name, "reason": reason}]}, []
    unchecked: list[UncheckedCombination] = [
        {
            "rule_id": "S-00",
            "name": f"{signature(method)} 各狀態的結果",
            "reason": "這個方法的寫法無法加上記錄結果的程式",
        }
        for method in methods
        if method.get("calls", []) is None
    ]
    checked: list[CheckedCombination] = []
    missing: list[MissingCombination] = []
    released: dict[str, str] = {}
    entries = [
        (index, method, name)
        for index, method in enumerate(methods)
        for name in method.get("objects", [])
    ]
    outcomes = [missing_outcomes(method, index in combined) for index, method in enumerate(methods)]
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
        name = f"{signature(method)} 的 {target}"
        total = sum(map(len, constants.values()))
        lines = []
        for property_name, values in constants.items():
            untested = [value for value in values if value not in seen[property_name]]
            lines += [f"{property_name} = {value}" if property_name else value for value in untested]
        covered = sum(map(len, seen.values()))
        # 沒出現過的狀態先補；結果等狀態齊了才知道缺哪些，所以只算進目前缺的項數。
        lines += outcomes[index].get(target, [])
        total += len(outcomes[index].get(target, []))
        checked.append({"rule_id": rule_id, "name": name, "total": total, "covered": covered})
        numbered = {line_id("S", f"{number} {line}"): line for line in lines}
        remaining = release(name, numbered, explained, released)
        if remaining:
            missing.append(missing_item(name, total, len(remaining), remaining))
    return {"checked": checked, "unchecked": unchecked, "explained": released}, missing


def line_id(prefix: str, text: str) -> str:
    """編號只由內容決定；補了別的測試也不會變成指向另一項，才能在 rule_issues 引用。"""
    return f"{prefix}-{int(sha256(text.encode()).hexdigest(), 16) % 10**8:08d}"


def release(
    name: str, numbered: dict[str, str], explained: set[str], released: dict[str, str]
) -> list[str]:
    """把說明過的項目記進 `released`，回傳還沒說明的行。一個說明只放行它寫的那一行。"""
    released.update({key: f"{name}：{line}" for key, line in numbered.items() if key in explained})
    return [f"{key}：{line}" for key, line in numbered.items() if key not in explained]


def missing_item(name: str, total: int, count: int, lines: list[str]) -> MissingCombination:
    # 每一行都要補測或說明，少列會多花驗證次數。
    return {"name": name, "total": total, "missing_count": count, "missing": lines}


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
            positions = list(range(len(method["types"])))
            requirements.append((f"C-{number:02d}", signature(method), [(method, positions)]))

    explained = {issue["rule_id"] for issue in issues}
    checked: list[CheckedCombination] = []
    missing: list[MissingCombination] = []
    released: dict[str, str] = {}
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
        # 任務單規則的說明只針對規則本身，沒測的組合仍要逐行說明。
        numbered = {line_id("C", f"{rule_id} {name} {row}"): row for row in grouped(untested)}
        remaining = release(name, numbered, explained, released)
        if remaining:
            missing.append(missing_item(name, total, len(untested), remaining))
    combined = handled | {index for index, _ in automatic}
    states, missing_states = check_states(methods, combined, explained)
    return {
        "checked": checked + states["checked"],
        "unchecked": unchecked + states["unchecked"],
        "explained": released | states.get("explained", {}),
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
