"""單元測試工具之間交換的資料格式。

這些紀錄由一支工具寫進 Git 目錄，再由另一支工具讀出來。寫在這裡，欄位改名或刪除時，
型別檢查會指出所有還在使用舊欄位的地方，不必等到發布時才出錯。
"""

from __future__ import annotations

from typing import Any, Literal, NotRequired, TypeAlias, TypedDict

# 驗證工具可能回傳的狀態。子代理的提示詞與 PR 說明都要涵蓋每一種，由 test_repository.py 核對。
ValidationStatus: TypeAlias = Literal[
    "validation-passed",
    "attempt-limit-reached",
    "brief-changed",
    "cancelled",
    "candidate-not-executed",
    "combinations-not-covered",
    "coverage-below-threshold",
    "coverage-report-invalid",
    "environment-failed",
    "java-environment-failed",
    "lint-failed",
    "maven-failed",
    "mutation-survived",
    "mutation-timeout",
    "mutation-tool-failed",
    "rules-not-covered",
    "test-case-not-executed",
    "test-cases-removed",
    "test-failed",
    "unexpected-file-changes",
    "validation-failed",
    "validation-timeout",
    "validation-tool-failed",
]


# 任務單


class Quote(TypedDict):
    # 工具核對過原文後填入的位置，格式是 `檔案:行號`。
    location: str
    text: str


class Suspicion(TypedDict):
    """協調代理認為程式可能有錯的理由；沒有規格可以確認，只供工程師判斷。"""

    kind: Literal["inconsistent", "contradicts-text"]
    example: str
    quotes: list[Quote]


class BriefRule(TypedDict):
    id: str
    rule: str
    source: str
    basis: Literal["spec", "code"]
    pitfall: str | None
    combinations: list[str]
    # 舊版紀錄沒有這一項。
    suspicion: NotRequired[Suspicion | None]


class Brief(TypedDict):
    version: int
    target_class: str
    specs: list[str]
    rules: list[BriefRule]
    unclear: list[str]


# 驗證


class RuleIssue(TypedDict):
    rule_id: str
    kind: str
    reason: str


class DescribedRuleIssue(RuleIssue):
    rule: str


class CheckedCombination(TypedDict):
    rule_id: str
    name: str
    total: int
    covered: int


class UncheckedCombination(TypedDict):
    rule_id: str
    name: str
    reason: str


class MissingCombination(TypedDict):
    # 編號寫在 missing 的每一行，說明一行不會連帶放行其他行。
    name: str
    total: int
    missing_count: int
    missing: list[str]


class Combinations(TypedDict):
    checked: list[CheckedCombination]
    unchecked: list[UncheckedCombination]
    # AI 說明過而放行的組合與物件狀態：編號對應內容。
    explained: NotRequired[dict[str, str]]
    # 只有 CI 會填：本機缺組合時直接不通過。
    missing: NotRequired[list[MissingCombination]]


class Crash(TypedDict):
    """測試通過，但受測類別漏出沒有人刻意丟出的例外。"""

    exception: str
    location: str
    code: str
    tests: list[str]


class Survivor(TypedDict):
    """突變測試沒抓到的改法。"""

    id: str
    line: int
    operator: str
    original: str
    mutated: str
    hint: str


class MutationSummary(TypedDict):
    total: int
    detected: int
    timed_out: int
    survived: int


class Coverage(TypedDict):
    target_class: str
    counter: str
    covered: int
    missed: int
    percent: float
    minimum_percent: int
    passed: bool
    missed_lines: list[int]
    xml: str
    exec: str


# `class` 是保留字，只能用這種寫法宣告。
CandidateTests = TypedDict(
    "CandidateTests",
    {"class": str, "tests": int, "executed": int, "skipped": int, "reports": list[str]},
)


class PluginUpgrade(TypedDict):
    plugin: str
    project_version: str
    validation_version: str


class JavaSummary(TypedDict):
    jdk_version: int
    note: NotRequired[str]
    plugin_upgrades: NotRequired[list[PluginUpgrade]]


class Validation(TypedDict):
    """驗證過程的量測；越後面的檢查越晚執行，提早停止時就沒有後面的欄位。"""

    java: JavaSummary
    command: str
    exit_code: int
    timed_out: bool
    candidate_tests: NotRequired[CandidateTests]
    rule_tests: NotRequired[dict[str, list[str]]]
    coverage: NotRequired[Coverage]
    combinations: NotRequired[Combinations]
    crashes: NotRequired[list[Crash]]
    mutation: NotRequired[MutationSummary]


class LintViolation(TypedDict):
    rule: str
    lines: list[int]
    fix: str


class MissingRule(TypedDict):
    rule_id: str
    rule: str
    source: str


class SurefireFailures(TypedDict):
    failures: list[dict[str, Any]]


class Attempts(TypedDict):
    used: int
    maximum: int
    remaining: int


class FailureDetails(TypedDict, total=False):
    """各種失敗附帶的診斷；精簡回饋依這些欄位挑出要給代理的內容。"""

    validation: Validation
    diagnostic_field: str
    unexpected_files: list[str]
    lint_violations: list[LintViolation]
    maven_errors: str
    maven_output: str
    surefire_failures: SurefireFailures
    missing_test_cases: list[str]
    missing_rules: list[MissingRule]
    unknown_rule_ids: list[str]
    missing_combinations: list[MissingCombination]
    removed_test_cases: list[str]
    mutation_survivors: list[Survivor]
    attempts: Attempts


class ValidationResult(FailureDetails):
    """驗證工具一次執行的完整結果，還沒精簡。"""

    status: ValidationStatus
    message: str
    target_class: str
    test_file: str
    worktree: str


class ValidationRecord(TypedDict):
    """每次驗證留下的紀錄；提交與發布工具依此判斷能不能發布。"""

    attempt: int
    finished_at: str
    seconds: float
    target_class: str
    test_sha256: str | None
    case_ids: list[str]
    expected: dict[str, str]
    brief_sha256: str | None
    rule_issues: list[DescribedRuleIssue]
    feedback_mode: str
    status: ValidationStatus
    lint_rules: NotRequired[list[str]]
    failed_tests: NotRequired[int]
    tests: NotRequired[int]
    line_coverage_percent: NotRequired[float]
    rule_tests: NotRequired[dict[str, list[str]]]
    combinations: NotRequired[Combinations]
    crashes: NotRequired[list[Crash]]
    mutation: NotRequired[MutationSummary]
    mutation_survivors: NotRequired[list[Survivor]]


# 提交與發布


class Decision(TypedDict):
    summary: str
    locations: list[str]


class TestedRule(TypedDict):
    rule: str
    spec: str
    tests: list[str]


class Assumption(TypedDict):
    behavior: str
    code: str
    tests: list[str]


class Untested(TypedDict):
    behavior: str
    reason: str


class ExplainedSurvivor(Survivor):
    claim: str
    claim_reason: str


class Verdict(TypedDict):
    verdict: str
    reason: str
    evidence: list[str]


class ReviewedSurvivor(ExplainedSurvivor):
    # 協調代理還沒判斷時沒有這些欄位。
    verdict: NotRequired[str]
    reason: NotRequired[str]
    evidence: NotRequired[list[str]]


class SurvivorReview(TypedDict):
    test_sha256: str
    verdicts: dict[str, Verdict]


class Finding(TypedDict):
    """SpotBugs 找到的一種問題；同一種寫在多行時合併。"""

    pattern: str
    message: str
    locations: list[str]


class StaticAnalysis(TypedDict):
    findings: list[Finding]
    # 沒有執行成功的原因；成功時是 None。
    problem: str | None


class BlockedSubmission(TypedDict):
    outcome: Literal["blocked"]
    decisions: list[Decision]
    untested: list[Untested]
    blocked_reason: str


class UnrelatedFieldTest(TypedDict):
    method: str
    fields: list[str]
    source: str


class UnrelatedFieldTests(TypedDict):
    """工具產生的測試：換掉方法用不到的欄位，結果應該不變。"""

    helpers: str
    tests: list[UnrelatedFieldTest]


class PassedSubmission(TypedDict):
    outcome: Literal["passed"]
    decisions: list[Decision]
    rules: list[TestedRule]
    assumptions: list[Assumption]
    untested: list[Untested]
    test_sha256: str
    survivors: list[ExplainedSurvivor]
    commit_sha: str
    # 產生失敗時只有原因；舊版紀錄兩個都沒有。
    unrelated_fields: NotRequired[UnrelatedFieldTests]
    unrelated_fields_problem: NotRequired[str]
    # 舊版紀錄沒有這一項。
    static_analysis: NotRequired[StaticAnalysis]


Submission: TypeAlias = BlockedSubmission | PassedSubmission


class Assignment(TypedDict):
    target_class: str
    worktree: str
    # 舊版留下的紀錄沒有這一項。
    test_file: NotRequired[str]


class PullRequest(TypedDict):
    feature: str
    status: str
    classes: list[str]
    message: NotRequired[str]
    pr_url: NotRequired[str]
    branch: NotRequired[str]
    worktree: NotRequired[str]


class SpecReading(TypedDict):
    """協調代理用工具讀過規格的哪些部分；規格改過就要重讀。"""

    sha256: str
    read: list[int]


class UnusedSpec(TypedDict):
    path: str
    reason: str
    # 內文提到的受測類別；有提到卻沒用，要請工程師確認。
    mentions: list[str]


class Run(TypedDict):
    base_commit: str
    worktrees: list[Assignment]
    skipped: dict[str, int]
    pull_requests: list[PullRequest]
    # 舊版紀錄沒有這個欄位。
    finished: NotRequired[bool]
    remote: NotRequired[str]
    base_branch: NotRequired[str]
    unused_specs: NotRequired[list[UnusedSpec]]
    unreadable_specs: NotRequired[list[str]]


# 計畫


class InventoryType(TypedDict):
    source_sha256: str
    signals: str
    excluded: str | None
    unsupported: bool
    has_test: bool
    test_branch: str | None
    in_scope: bool
    requested: bool
    redo: bool


class Inventory(TypedDict):
    head: str
    types: dict[str, InventoryType]
    shown: list[str]


class SkipEntry(TypedDict):
    action: Literal["skip"]
    order: int
    source_sha256: str
    reason: str


class TestEntry(TypedDict):
    action: Literal["test"]
    order: int
    source_sha256: str
    redo: bool
    starts: int
    # 派出後才有。
    run_id: NotRequired[str]
    worktree: NotRequired[str]


Plan: TypeAlias = dict[str, SkipEntry | TestEntry]
