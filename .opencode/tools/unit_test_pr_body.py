"""產生單元測試 PR 的說明：要工程師決定的事放最前面，數字一律來自工具紀錄。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from pull_request_platforms import description_length
from unit_test_rules import expected_changes
from unit_test_survivors import NO_EFFECT, SPEC_CONFLICT

MAXIMUM_LISTED_SURVIVORS = 3
MAXIMUM_LISTED_CHANGES = 5
ISSUE_TEXT = {"incorrect": "AI 認為有誤", "cannot-test": "AI 說測不到"}
STATUS_TEXT = {
    "lint-failed": "違反固定規則",
    "test-failed": "測試失敗",
    "maven-failed": "Maven 編譯或執行失敗",
    "validation-timeout": "Maven 逾時",
    "candidate-not-executed": "測試沒有全部執行",
    "test-case-not-executed": "有案例沒有對應的測試",
    "coverage-below-threshold": "行覆蓋率不足",
    "rules-not-covered": "任務單有規則沒有測試",
    "combinations-not-covered": "可列舉的組合沒有測完",
    "brief-changed": "任務單被改過",
    "mutation-survived": "突變測試有改法沒抓到",
    "mutation-timeout": "突變測試逾時",
    "weak-tests": "有測試沒有真正驗證行為",
    "test-cases-removed": "刪掉了先前的案例",
    "java-environment-failed": "缺少可用的 JDK",
    "environment-failed": "下載或網路問題",
    "unexpected-file-changes": "改到測試檔以外的檔案",
    "validation-passed": "通過",
}


@dataclass
class ClassReport:
    target_class: str
    submission: dict[str, Any] | None = None
    validations: list[dict[str, Any]] = field(default_factory=list)
    # 有值表示沒有收進 PR。
    excluded_reason: str | None = None
    # 突變測試沒抓到的改法，附上協調代理的判斷。
    survivors: list[dict[str, Any]] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.target_class.rsplit(".", 1)[-1]

    @property
    def decisions(self) -> list[dict[str, Any]]:
        """規格矛盾造成的漏測也要工程師決定，和子代理提出的問題列在一起。"""
        if not self.submission:
            return []
        return self.submission["decisions"] + [
            {
                "summary": f"第 {item['line']} 行 `{item['original']}` 改成 `{item['mutated']}` "
                f"測試抓不到，因為規格沒有一致的答案：{item['reason']}",
                "locations": item["evidence"],
            }
            for item in self.survivors
            if item.get("verdict") == SPEC_CONFLICT
        ]

    @property
    def rule_issues(self) -> list[dict[str, str]]:
        return self.latest.get("rule_issues", [])

    @property
    def latest(self) -> dict[str, Any]:
        return self.validations[-1] if self.validations else {}


def plain(text: str) -> str:
    """AI 寫的文字只當純文字顯示，避免撐破表格、插入圖片、通知他人或關閉議題。"""
    text = " ".join(text.split()).replace("|", "\\|")
    parts = text.split("`")
    if len(parts) % 2 == 0:
        parts = ["".join(parts)]
    for index in range(0, len(parts), 2):
        part = parts[index].replace("<", "&lt;").replace("[", "\\[")
        parts[index] = re.sub(r"([@#])(?=\w)", "\\1\u200b", part)
    return "`".join(parts)


def places(locations: list[str]) -> str:
    return "、".join(f"`{location}`" for location in locations)


def validation_status(report: ClassReport) -> str:
    if not report.validations:
        return "沒有驗證過"
    status = report.latest["status"]
    return f"驗證 {len(report.validations)} 次，最後結果：{STATUS_TEXT.get(status, status)}"


def rule_issue_lines(reports: list[ClassReport]) -> list[str]:
    return [
        f"- **{report.name}** 的規則「{plain(issue['rule'] or issue['rule_id'])}」："
        f"{ISSUE_TEXT[issue['kind']]}，理由是「{plain(issue['reason'])}」"
        for report in reports
        for issue in report.rule_issues
    ]


def expected_change_lines(reports: list[ClassReport]) -> list[str]:
    lines: list[str] = []
    for report in reports:
        changes = expected_changes(report.validations)
        lines += [
            f"- **{report.name}** {change['id']}：測試失敗後，AI 把預期結果從"
            f"「{plain(change['before'])}」改成「{plain(change['after'])}」，請確認符合規格"
            for change in changes[:MAXIMUM_LISTED_CHANGES]
        ]
        if len(changes) > MAXIMUM_LISTED_CHANGES:
            lines.append(f"- {report.name} 另有 {len(changes) - MAXIMUM_LISTED_CHANGES} 個預期結果改過")
    return lines


def unchecked_combination_lines(included: list[ClassReport]) -> list[str]:
    return [
        f"- {report.name}：{plain(item['name'])} 的組合沒有由工具核對（{plain(item['reason'])}）"
        for report in included
        for item in report.latest.get("combinations", {}).get("unchecked", [])
    ]


def decision_lines(reports: list[ClassReport]) -> list[str]:
    lines = [
        f"- **{report.name}**{'（沒有收進這個 PR）' if report.excluded_reason else ''}："
        f"{plain(decision['summary'])}（{places(decision['locations'])}）"
        for report in reports
        for decision in report.decisions
    ]
    lines += rule_issue_lines(reports)
    lines += expected_change_lines(reports)
    return lines or ["無"]


def no_effect_lines(included: list[ClassReport]) -> list[str]:
    lines = [
        f"- **{report.name}** 第 {item['line']} 行 {plain(item['original'])} → "
        f"{plain(item['mutated'])}：{plain(item['reason'])}（{places(item['evidence'])}）"
        for report in included
        for item in report.survivors
        if item.get("verdict") == NO_EFFECT
    ]
    if not lines:
        return []
    return [
        "",
        "**改壞了也沒差，所以沒有測試能抓到。** 理由由 AI 判斷，請確認是否成立：",
        "",
        *lines,
    ]


def table_lines(
    included: list[ClassReport], key: str, text: str, place: str, header: str
) -> list[str]:
    lines: list[str] = []
    for report in included:
        entries = report.submission[key]
        if entries:
            lines += [f"**{report.name}**", "", header, "| --- | --- | --- |"]
            lines += [
                f"| {plain(entry[text])} | `{entry[place]}` | "
                f"{'<br>'.join(f'`{name}`' for name in entry['tests'])} |"
                for entry in entries
            ]
            lines.append("")
    return lines or ["無", ""]


def count_lines(included: list[ClassReport], key: str) -> list[str]:
    lines = [
        f"- {report.name}：{len(report.submission[key])} 條"
        for report in included
        if report.submission[key]
    ]
    return [*(lines or ["無"]), ""]


def untested_lines(reports: list[ClassReport]) -> list[str]:
    lines = [
        f"- {report.name}：{plain(item['behavior'])}（{plain(item['reason'])}）"
        for report in reports
        if report.submission
        for item in report.submission["untested"]
    ]
    return lines + unchecked_combination_lines(reports) or ["無"]


def mutation_lines(included: list[ClassReport], excluded: list[ClassReport]) -> list[str]:
    lines = [
        "故意改壞程式，看測試會不會失敗：",
        "",
        "| 類別 | 改壞次數 | 抓到 | 沒抓到 |",
        "| --- | --- | --- | --- |",
    ]
    for report in included:
        mutation = report.latest["mutation"]
        lines.append(
            f"| {report.name} | {mutation['total']} | {mutation['detected']} | {mutation['survived']} |"
        )
    if any(report.survivors for report in included):
        lines += ["", "收進來的類別沒抓到的改法，理由都在第 1 節。"]
    lines.append("")
    for report in excluded:
        survivors = report.latest.get("mutation_survivors", [])
        for survivor in survivors[:MAXIMUM_LISTED_SURVIVORS]:
            lines.append(
                f"- {report.name}（沒有收進這個 PR）第 {survivor['line']} 行沒抓到："
                f"{plain(survivor['original'])} → {plain(survivor['mutated'])}"
            )
        omitted = report.latest.get("mutation", {}).get("survived", 0) - len(
            survivors[:MAXIMUM_LISTED_SURVIVORS]
        )
        if omitted > 0:
            lines.append(f"- {report.name} 另有 {omitted} 個沒抓到的改法未列出")
    return lines


def render(
    included: list[ClassReport],
    excluded: list[ClassReport],
    skipped: dict[str, int],
    tests: int,
    *,
    detailed: bool,
) -> str:
    if detailed:
        rules = table_lines(included, "rules", "rule", "spec", "| 規則 | 規格 | 測試 |")
        assumptions = table_lines(
            included, "assumptions", "behavior", "code", "| 行為 | 程式 | 測試 |"
        )
    else:
        rules = ["內容超過平台的長度上限，只列數量：", "", *count_lines(included, "rules")]
        assumptions = count_lines(included, "assumptions")
    lines = [
        "## 1. 要你決定的事",
        "",
        *decision_lines([*included, *excluded]),
        *no_effect_lines(included),
        "",
        "## 2. 測了哪些規則",
        "",
        *rules,
        "## 3. 規格沒寫，照現有程式推測",
        "",
        *assumptions,
        "## 4. 突變測試",
        "",
        *mutation_lines(included, excluded),
        "",
        "## 5. 沒有測到的部分",
        "",
        "沒有收進來的類別：",
        "",
        *([f"- **{report.name}**：{plain(report.excluded_reason)}" for report in excluded] or ["無"]),
    ]
    if skipped:
        reasons = "、".join(f"{plain(reason)} {count} 個" for reason, count in skipped.items())
        lines += ["", f"另有 {sum(skipped.values())} 個類別這次沒有排入：{reasons}。"]
    lines += [
        "",
        "已收進來的類別中，沒有測到的行為：",
        "",
        *untested_lines(included),
        "",
        "---",
        f"{len(included)} 個測試類別放在一起重跑，{tests} 個測試全部通過。"
        "每個類別一個 commit，不要的可以單獨拿掉。"
        "第 1 到 3 節的文字由 AI 撰寫，工具只核對過位置和測試名稱存在；其餘由工具產生。",
        "",
    ]
    return "\n".join(lines)


def pull_request_body(
    included: list[ClassReport],
    excluded: list[ClassReport],
    skipped: dict[str, int],
    tests: int,
    limit: int | None,
) -> str:
    body = render(included, excluded, skipped, tests, detailed=True)
    if limit is not None and description_length(body) > limit:
        body = render(included, excluded, skipped, tests, detailed=False)
    return body
