"""任務單：協調代理列出一個型別要測的規則，由工具編號、存檔並分批交給子代理。

任務單放在工作樹專屬的 Git 目錄，子代理改不到。驗證工具可依規則編號檢查有沒有遺漏。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any, Literal, cast

from maven_layout import SOURCE_ROOT, class_path, is_source, source_modules
from unit_test_records import Brief, BriefRule
from unit_test_suspicions import check_suspicion
from unit_test_worktree import brief_file, read_record, write_record

BATCH_SIZE = 5
SPEC_ROOT = "openspec/specs/"
SCENARIO = "#### Scenario: "
# /unit-test-spec 寫入的情境，最後一行記錄這條規則屬於哪支程式。
CONFIRMED_CODE = re.compile(r"<!-- ([^#\s]+\.java)#([\w$]+) -->")


def read_brief(worktree: Path) -> Brief | None:
    return cast(Brief | None, read_record(brief_file(worktree)))


def write_brief(worktree: Path, brief: Brief) -> None:
    write_record(brief_file(worktree), brief)


def uncovered_confirmed_rules(
    repo: Path, target_class: str, sources: list[str]
) -> list[str]:
    """工程師回答過的規則一定要排進任務單，不能靠協調代理記得。"""
    cited = set()
    for source in sources:
        path, _, lines = source.partition(":")
        if lines:
            first, _, last = lines.partition("-")
            cited |= {(path, n) for n in range(int(first), int(last or first) + 1)}
    source_file = f"/{SOURCE_ROOT / class_path(target_class)}"
    missing = []
    for file in sorted((repo / SPEC_ROOT).rglob("spec.md")):
        name = file.relative_to(repo).as_posix()
        start = 1
        text = file.read_text(encoding="utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), start=1):
            if line.startswith(SCENARIO):
                start = number
            match = CONFIRMED_CODE.fullmatch(line.strip())
            if match and f"/{match[1]}".endswith(source_file):
                if not cited & {(name, n) for n in range(start, number + 1)}:
                    missing.append(f"{name}:{start}-{number}")
    return missing


def type_exists(repo: Path, name: str) -> bool:
    """接受頂層型別與寫在其他型別裡面的巢狀型別。"""
    parts = name.split(".")
    return any(
        (repo / module / SOURCE_ROOT / PurePosixPath(*parts[:end]).with_suffix(".java")).is_file()
        for module in source_modules(repo)
        for end in range(len(parts), 0, -1)
    )


def build_brief(
    repo: Path,
    target_class: str,
    request: dict[str, Any],
    is_specification: Callable[[str], bool],
    location_problem: Callable[[Path, str], str | None],
    *,
    include_rules: bool = True,
) -> tuple[Brief, list[str]]:
    """回傳任務單與格式問題；位置必須真的存在，避免協調代理憑印象填寫。"""
    problems = []
    for path in request["specs"]:
        resolved = (repo / path).resolve()
        if (
            ".." in PurePosixPath(path).parts
            or not is_specification(path)
            or not resolved.is_relative_to(repo)
            or not resolved.is_file()
        ):
            problems.append(f"規格檔不存在或不在允許的位置：{path}")
    rules: list[BriefRule] = []
    for number, item in enumerate(request["rules"], start=1):
        source = item["source"]
        basis: Literal["spec", "code"] = "spec" if is_specification(source) else "code"
        # 含 .. 的路徑可能借規格資料夾的名義指到別的檔案。
        if ".." in PurePosixPath(source).parts or (
            basis == "code" and not is_source(source)
        ):
            problems.append(
                f"規則出處必須是規格檔行號或 {SOURCE_ROOT} 的方法：{source}"
            )
        elif problem := location_problem(repo, source):
            problems.append(problem)
        combinations = item.get("combinations") or []
        problems += [
            f"找不到 combinations 的型別：{name}"
            for name in combinations
            if not type_exists(repo, name)
        ]
        suspicion, found = check_suspicion(repo, item.get("suspicion"), basis, target_class)
        problems += found
        rules.append(
            {
                "id": f"R-{number:02d}",
                "rule": item["rule"],
                "source": source,
                "basis": basis,
                "pitfall": item.get("pitfall"),
                "combinations": combinations,
                "suspicion": suspicion,
            }
        )
    if not rules:
        problems.append("rules 至少要有一條")
    if not problems and (
        missing := uncovered_confirmed_rules(
            repo, target_class, [item["source"] for item in request["rules"]]
        )
    ):
        problems.append(
            f"工程師確認過的規則沒有排進 rules，請各加一條並以下列位置為 source：{'、'.join(missing)}"
        )
    brief: Brief = {
        "version": 1,
        "target_class": target_class,
        "specs": request["specs"],
        "rules": rules if include_rules else [],
        "unclear": request["unclear"] if include_rules else [],
    }
    return brief, [f"{target_class}：{problem}" for problem in problems]


def brief_batch(brief: Brief, number: int) -> dict[str, Any]:
    """一次只給幾條規則，減少小模型遺漏；第一批附上整個型別共用的資訊。"""
    rules = brief["rules"]
    batches = max(1, -(-len(rules) // BATCH_SIZE))
    if not 1 <= number <= batches:
        raise ValueError(f"batch 必須介於 1 到 {batches}")
    result: dict[str, Any] = {
        "batch": number,
        "batches": batches,
        "rules": [
            # 子代理照現有程式寫測試；懷疑的理由是給工程師看的，給了反而會改寫預期結果。
            {key: value for key, value in rule.items() if value and key != "suspicion"}
            for rule in rules[(number - 1) * BATCH_SIZE : number * BATCH_SIZE]
        ],
    }
    if number == 1:
        result["specs"] = brief["specs"]
        if brief["unclear"]:
            result["unclear"] = brief["unclear"]
    return result
