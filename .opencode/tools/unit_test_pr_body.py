"""產生單元測試 PR 的說明：要工程師決定的事放最前面，數字一律來自工具紀錄。"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import NamedTuple

from pull_request_platforms import description_length
from unit_test_records import (
    Brief,
    Crash,
    UnrelatedFieldTests,
    Decision,
    DescribedRuleIssue,
    PassedSubmission,
    ReviewedSurvivor,
    StaticAnalysis,
    Submission,
    UnusedSpec,
    ValidationRecord,
    ValidationStatus,
)
from unit_test_rules import expected_changes
from unit_test_suspicions import brief_decisions, crash_decisions, finding_decisions
from unit_test_survivors import NO_EFFECT, SPEC_CONFLICT

MAXIMUM_LISTED_SURVIVORS = 3
MAXIMUM_LISTED_CHANGES = 5
ISSUE_TEXT = {"incorrect": "AI 認為有誤", "cannot-test": "AI 說測不到"}
STATUS_TEXT: dict[ValidationStatus, str] = {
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
    "test-cases-removed": "刪掉了先前的案例",
    "java-environment-failed": "缺少可用的 JDK",
    "environment-failed": "下載或網路問題",
    "unexpected-file-changes": "改到測試檔以外的檔案",
    "validation-passed": "通過",
    "attempt-limit-reached": "已達驗證次數上限",
    "cancelled": "驗證被取消",
    "coverage-report-invalid": "讀不到覆蓋率報告",
    "mutation-tool-failed": "突變測試工具無法執行",
    "validation-failed": "驗證沒有完成",
    "validation-tool-failed": "驗證工具無法執行",
}


@dataclass
class ClassReport:
    target_class: str
    submission: Submission | None = None
    validations: list[ValidationRecord] = field(default_factory=list)
    # 有值表示沒有收進 PR。
    excluded_reason: str | None = None
    # 突變測試沒抓到的改法，附上協調代理的判斷。
    survivors: list[ReviewedSurvivor] = field(default_factory=list)
    # 照程式推測、但在測試檔裡找不到宣告而沒有加註解的測試方法。
    unmarked: list[str] = field(default_factory=list)
    # 沒有加上「無關欄位」測試的原因；沒有適用的方法時不算。
    unrelated_problem: str | None = None
    brief: Brief | None = None

    @property
    def name(self) -> str:
        return self.target_class.rsplit(".", 1)[-1]

    @property
    def unrelated_fields(self) -> UnrelatedFieldTests | None:
        """要加進測試檔的「無關欄位」測試；沒有適用的方法或有問題時為 None。"""
        if self.submission is None or self.submission["outcome"] != "passed":
            return None
        generated = self.submission.get("unrelated_fields")
        return generated if generated and generated["tests"] and not self.unrelated_problem else None

    @property
    def passed(self) -> PassedSubmission:
        """只有收進 PR 的類別才有完整的提交內容。"""
        if self.submission is None or self.submission["outcome"] != "passed":
            raise ValueError(f"{self.target_class} 沒有通過的提交")
        return self.submission

    @property
    def decisions(self) -> list[Decision]:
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
    def rule_tests(self) -> dict[str, list[str]]:
        return self.latest.get("rule_tests", {}) if self.latest else {}

    @property
    def crashes(self) -> list[Crash]:
        """規格本來就要求丟出的例外不算可疑，所以排除依規格寫的測試。"""
        specified = {
            name
            for rule in (self.brief["rules"] if self.brief else [])
            if rule["basis"] == "spec"
            for name in self.rule_tests.get(rule["id"], [])
        }
        if self.submission and self.submission["outcome"] == "passed":
            specified |= {name for item in self.submission["rules"] for name in item["tests"]}
        found = self.latest.get("crashes", []) if self.latest else []
        remaining: list[Crash] = [
            {**item, "tests": [name for name in item["tests"] if name not in specified]} for item in found
        ]
        return [item for item in remaining if item["tests"]]

    @property
    def static_analysis(self) -> StaticAnalysis | None:
        if self.submission and self.submission["outcome"] == "passed":
            return self.submission.get("static_analysis")
        return None

    @property
    def suspicions(self) -> list[Decision]:
        """沒有規格可以確認、但程式可能有錯的地方。"""
        return [
            *crash_decisions(self.crashes),
            *finding_decisions(self.static_analysis),
            *brief_decisions(self.brief, self.rule_tests),
        ]

    @property
    def suspect_tests(self) -> set[str]:
        """把可疑結果當成正確的測試。"""
        suspected = [rule["id"] for rule in self.brief["rules"] if rule.get("suspicion")] if self.brief else []
        return {name for item in self.crashes for name in item["tests"]} | {
            name for rule_id in suspected for name in self.rule_tests.get(rule_id, [])
        }

    @property
    def rule_issues(self) -> list[DescribedRuleIssue]:
        return self.latest["rule_issues"] if self.latest else []

    @property
    def latest(self) -> ValidationRecord | None:
        return self.validations[-1] if self.validations else None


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
    if report.latest is None:
        return "沒有驗證過"
    return f"驗證 {len(report.validations)} 次，最後結果：{STATUS_TEXT[report.latest['status']]}"


def unreachable(issue: DescribedRuleIssue) -> bool:
    """工具列出的組合與物件狀態多半不可能發生，不需要工程師決定；任務單的規則才需要。"""
    return issue["kind"] == "cannot-test" and not issue["rule_id"].startswith("R-")


def rule_issue_lines(reports: list[ClassReport]) -> list[str]:
    return [
        f"- **{report.name}** 的規則「{plain(issue['rule'] or issue['rule_id'])}」："
        f"{ISSUE_TEXT[issue['kind']]}，理由是「{plain(issue['reason'])}」"
        for report in reports
        for issue in report.rule_issues
        if not unreachable(issue)
    ]


def unreachable_lines(reports: list[ClassReport]) -> list[str]:
    return [
        f"- {report.name}：{plain(issue['rule'] or issue['rule_id'])}（AI 說測不到：{plain(issue['reason'])}）"
        for report in reports
        for issue in report.rule_issues
        if unreachable(issue)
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
        f"- {report.name}：{plain(item['name'])}{'' if item['rule_id'] == 'S-00' else ' 的組合'}"
        f"沒有由工具核對（{plain(item['reason'])}）"
        for report in included
        if report.latest and "combinations" in report.latest
        for item in report.latest["combinations"]["unchecked"]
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
    return lines


def suspicion_lines(reports: list[ClassReport]) -> list[str]:
    """依證據的可信度分開列；同一組矛盾牽涉兩個類別時只列一次。"""
    groups: tuple[tuple[str, Callable[[ClassReport], list[Decision]]], ...] = (
        ("測試實際跑到的例外，確定會發生：", lambda report: crash_decisions(report.crashes)),
        (
            "SpotBugs 自動掃描的結果，可能誤報；代號的說明在 https://spotbugs.readthedocs.io/en/stable/bugDescriptions.html ：",
            lambda report: finding_decisions(report.static_analysis),
        ),
        (
            "AI 讀程式時發現的矛盾；工具只核對過原文存在，是否真的矛盾、舉的例子對不對，沒有驗證：",
            lambda report: brief_decisions(report.brief, report.rule_tests),
        ),
    )
    lines: list[str] = []
    seen: set[frozenset[str]] = set()
    for title, select in groups:
        items = []
        for report in reports:
            for item in select(report):
                places_key = frozenset(item["locations"])
                if places_key not in seen:
                    items.append(f"- **{report.name}**：{plain(item['summary'])}（{places(item['locations'])}）")
                seen.add(places_key)
        if items:
            lines += [title, "", *items, ""]
    if not lines:
        return []
    return [
        "",
        "**程式可能有錯，但沒有規格可以確認。** 測試先照現在的結果寫，不代表正確：",
        "",
        *lines[:-1],
    ]


def unused_spec_lines(reports: list[ClassReport], unused: Sequence[UnusedSpec]) -> list[str]:
    """內文提到受測類別卻沒有任何規則引用，可能是 AI 漏看；沒提到的不列，避免干擾。"""
    names = {report.name for report in reports}
    lines = [
        f"- `{item['path']}`（內文提到 {'、'.join(mentioned)}）：{plain(item['reason'])}"
        for item in unused
        if (mentioned := [name for name in item["mentions"] if name in names])
    ]
    if not lines:
        return []
    return [
        "",
        "**AI 說用不到，但內文提到受測類別的規格。** 請確認裡面沒有漏掉的規則：",
        "",
        *lines,
    ]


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


class Row(NamedTuple):
    text: str
    place: str
    tests: list[str]


def rule_rows(report: ClassReport) -> list[Row]:
    return [Row(item["rule"], item["spec"], item["tests"]) for item in report.passed["rules"]]


def assumption_rows(report: ClassReport) -> list[Row]:
    return [
        Row(item["behavior"], item["code"], item["tests"])
        for item in report.passed["assumptions"]
    ]


def table_lines(tables: list[tuple[str, list[Row]]], header: str) -> list[str]:
    lines: list[str] = []
    for name, rows in tables:
        if rows:
            lines += [f"**{name}**", "", header, "| --- | --- | --- |"]
            lines += [
                f"| {plain(row.text)} | `{row.place}` | "
                f"{'<br>'.join(f'`{test}`' for test in row.tests)} |"
                for row in rows
            ]
            lines.append("")
    return lines or ["無", ""]


def mark_lines(included: list[ClassReport]) -> list[str]:
    if not any(report.passed["assumptions"] for report in included):
        return []
    lines = ["工具已在這些測試上方加註解：失敗代表行為變了，要再判斷是改壞還是刻意修改。同時也測到規格的，註解會寫明。", ""]
    unmarked = [f"`{report.name}Test#{name}`" for report in included for name in report.unmarked]
    if unmarked:
        lines += [f"找不到宣告、沒有加註解的測試：{'、'.join(unmarked)}", ""]
    return lines


def unrelated_lines(included: list[ClassReport]) -> list[str]:
    lines = []
    for report in included:
        if report.unrelated_problem is not None:
            lines.append(f"- {report.name}：沒有加上（{plain(report.unrelated_problem)}）")
        elif report.unrelated_fields is not None:
            names = dict.fromkeys(f"`{test['method']}`" for test in report.unrelated_fields["tests"])
            lines.append(f"- {report.name}：{'、'.join(names)}")
    if not lines:
        return []
    return [
        "工具另外產生的測試：換掉方法目前用不到的欄位，結果應該不變。"
        "失敗代表方法多用了某個欄位；如果本來就該用到，代表現在的程式漏了條件。",
        "",
        *lines,
        "",
    ]


def count_lines(tables: list[tuple[str, list[Row]]]) -> list[str]:
    lines = [f"- {name}：{len(rows)} 條" for name, rows in tables if rows]
    return [*(lines or ["無"]), ""]


def untested_lines(reports: list[ClassReport]) -> list[str]:
    lines = [
        f"- {report.name}：{plain(item['behavior'])}（{plain(item['reason'])}）"
        for report in reports
        if report.submission
        for item in report.submission["untested"]
    ]
    lines += [
        f"- {report.name}：沒有用 SpotBugs 掃描（{plain(analysis['problem'])}）"
        for report in reports
        if (analysis := report.static_analysis) and analysis["problem"]
    ]
    return lines + unreachable_lines(reports) + unchecked_combination_lines(reports) or ["無"]


def mutation_lines(included: list[ClassReport], excluded: list[ClassReport]) -> list[str]:
    lines = [
        "故意改壞程式，看測試會不會失敗：",
        "",
        "| 類別 | 改壞次數 | 抓到 | 沒抓到 |",
        "| --- | --- | --- | --- |",
    ]
    for report in included:
        mutation = report.latest.get("mutation") if report.latest else None
        if mutation is None:
            raise ValueError(f"{report.target_class} 沒有突變測試結果")
        lines.append(
            f"| {report.name} | {mutation['total']} | {mutation['detected']} | {mutation['survived']} |"
        )
    if any(report.survivors for report in included):
        lines += ["", "收進來的類別沒抓到的改法，理由都在第 1 節。"]
    lines.append("")
    for report in excluded:
        if report.latest is None or "mutation" not in report.latest:
            continue
        survivors = report.latest.get("mutation_survivors", [])
        for survivor in survivors[:MAXIMUM_LISTED_SURVIVORS]:
            lines.append(
                f"- {report.name}（沒有收進這個 PR）第 {survivor['line']} 行沒抓到："
                f"{plain(survivor['original'])} → {plain(survivor['mutated'])}"
            )
        omitted = report.latest["mutation"]["survived"] - len(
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
    unused_specs: Sequence[UnusedSpec],
    unreadable_specs: Sequence[str],
    *,
    detailed: bool,
) -> str:
    rule_tables = [(report.name, rule_rows(report)) for report in included]
    assumption_tables = [(report.name, assumption_rows(report)) for report in included]
    if detailed:
        rules = table_lines(rule_tables, "| 規則 | 規格 | 測試 |")
        assumptions = table_lines(assumption_tables, "| 行為 | 程式 | 測試 |")
    else:
        rules = ["內容超過平台的長度上限，只列數量：", "", *count_lines(rule_tables)]
        assumptions = count_lines(assumption_tables)
    decisions = decision_lines([*included, *excluded])
    suspicions = suspicion_lines([*included, *excluded])
    lines = [
        "## 1. 要你決定的事",
        "",
        *(decisions or ([] if suspicions else ["無"])),
        *(suspicions if decisions else suspicions[1:]),
        *no_effect_lines(included),
        *unused_spec_lines([*included, *excluded], unused_specs),
        "",
        "## 2. 測了哪些規則",
        "",
        *rules,
        "## 3. 規格沒寫，照現有程式推測",
        "",
        *mark_lines(included),
        *assumptions,
        *unrelated_lines(included),
        "## 4. 突變測試",
        "",
        *mutation_lines(included, excluded),
        "",
        "## 5. 沒有測到的部分",
        "",
        "沒有收進來的類別：",
        "",
        *([f"- **{report.name}**：{plain(report.excluded_reason or '')}" for report in excluded] or ["無"]),
    ]
    if skipped:
        reasons = "、".join(f"{plain(reason)} {count} 個" for reason, count in skipped.items())
        lines += ["", f"另有 {sum(skipped.values())} 個類別這次沒有排入：{reasons}。"]
    if unreadable_specs:
        lines += [
            "",
            "工具讀不出文字、AI 沒有看過的文件：" + "、".join(f"`{path}`" for path in unreadable_specs),
        ]
    lines += [
        "",
        "已收進來的類別中，沒有測到的行為：",
        "",
        *untested_lines(included),
        "",
        "---",
        f"{len(included)} 個測試類別放在一起重跑，{tests} 個測試全部通過。"
        "每個類別一個 commit，不要的可以單獨拿掉。"
        "第 1 到 3 節除了測試實際跑到的例外和 SpotBugs 的結果，都由 AI 撰寫，工具只核對過位置和測試名稱存在；其餘由工具產生。",
        "",
    ]
    return "\n".join(lines)


def pull_request_body(
    included: list[ClassReport],
    excluded: list[ClassReport],
    skipped: dict[str, int],
    tests: int,
    limit: int | None,
    unused_specs: Sequence[UnusedSpec] = (),
    unreadable_specs: Sequence[str] = (),
) -> str:
    specs = (unused_specs, unreadable_specs)
    body = render(included, excluded, skipped, tests, *specs, detailed=True)
    if limit is not None and description_length(body) > limit:
        body = render(included, excluded, skipped, tests, *specs, detailed=False)
    return body
