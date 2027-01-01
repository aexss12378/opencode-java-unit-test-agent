"""沒有規格可以核對時，找出程式可能有錯的地方，附上證據列在 PR 給工程師判斷。

三個來源，證據的可信度不同，PR 會分開說明：

1. 測試實際跑到、沒有人刻意丟出的例外：由工具記錄，確定會發生。
2. SpotBugs 在受測類別找到的錯誤寫法：由工具判斷，可能誤報。
3. 協調代理讀程式時發現的矛盾：工具只確認引用的原文存在，是否矛盾由 AI 判斷。

這些都不會擋下測試。沒有規格就沒有標準答案，工具不能替工程師認定程式是錯的。
"""

from __future__ import annotations

import re
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from java_environment import (
    JavaEnvironmentError,
    RunCommand,
    ToolDownloadError,
    ToolNetworkError,
    jdk_version,
    tool_classpath,
)
from maven_layout import SOURCE_ROOT, class_path, is_source, read_source, source_modules
from unit_test_records import (
    Brief,
    Crash,
    Decision,
    Finding,
    Quote,
    StaticAnalysis,
    Suspicion,
)

SPOTBUGS_DIRECTORY = Path(__file__).resolve().parent / "spotbugs"
# 4.9 起要用 Java 11 以上執行；4.8.6 是最後一個能在 Java 8 執行的版本。
SPOTBUGS_VERSION = "4.10.5"
SPOTBUGS_JAVA_8_VERSION = "4.8.6"
SPOTBUGS_TIMEOUT_SECONDS = 300
# 引用跨行時，中間可能隔著註解每行開頭的 * 或 //。
QUOTE_GAP = r"\s+(?:(?:\*|//)\s*)?"


# 協調代理發現的矛盾


def check_suspicion(
    repo: Path, item: dict[str, Any] | None, basis: str, target_class: str
) -> tuple[Suspicion | None, list[str]]:
    """核對引用的原文真的在程式裡，並由工具填入行號；理由成不成立，工具無法判斷。"""
    if item is None:
        return None, []
    if basis == "spec":
        return None, [
            "suspicion 只用在規格沒寫的規則；有規格時規則照規格寫，和程式的衝突會由子代理回報"
        ]
    problems: list[str] = []
    quotes: list[Quote] = []
    spans: list[tuple[str, int, int]] = []
    for quote in item["quotes"]:
        path, text = quote["path"], quote["text"]
        file = (repo / path).resolve()
        if not is_source(path) or not file.is_relative_to(repo) or not file.is_file():
            problems.append(f"suspicion 引用的檔案不存在，或不在 {SOURCE_ROOT}：{path}")
            continue
        source = read_source(file)
        found = list(re.finditer(QUOTE_GAP.join(map(re.escape, text.split())), source))
        if len(found) != 1:
            reason = f"出現 {len(found)} 次，請多引用一些" if found else "不在檔案裡，請逐字照抄"
            problems.append(f"suspicion 引用的原文{reason}：{path} 的「{text}」")
            continue
        start, end = found[0].span()
        if any(name == path and start < last and first < end for name, first, last in spans):
            problems.append(f"suspicion 要引用兩個不同的地方，這兩段重疊了：{path} 的「{text}」")
        spans.append((path, start, end))
        line = source.count("\n", 0, start) + 1
        quotes.append({"location": f"{path}:{line}", "text": " ".join(text.split())})
    own = f"/{SOURCE_ROOT / class_path(target_class)}"
    if not problems and not any(f"/{path}".endswith(own) for path, _, _ in spans):
        problems.append("suspicion 至少要有一段引用受測類別自己的程式")
    return {"kind": item["kind"], "example": item["example"], "quotes": quotes}, problems


def brief_decisions(brief: Brief | None, rule_tests: dict[str, list[str]]) -> list[Decision]:
    decisions: list[Decision] = []
    for rule in brief["rules"] if brief else []:
        suspicion = rule.get("suspicion")
        if not suspicion:
            continue
        kind = (
            "同一條規則，兩處算法不同"
            if suspicion["kind"] == "inconsistent"
            else "程式和它的註解、名稱或訊息矛盾"
        )
        quotes = "；".join(
            f"第 {item['location'].rpartition(':')[2]} 行「{item['text']}」"
            for item in suspicion["quotes"]
        )
        decisions.append(
            {
                "summary": f"{kind}：{suspicion['example']}。原文：{quotes}。"
                f"{locked(rule_tests.get(rule['id'], []))}",
                "locations": [item["location"] for item in suspicion["quotes"]],
            }
        )
    return decisions


def locked(tests: list[str]) -> str:
    """說明哪些測試目前把這個結果當成正確，工程師改程式時才知道要一起改。"""
    if not tests:
        return "沒有測試固定這個結果"
    return f"測試 {'、'.join(f'`{name}`' for name in tests)} 目前照程式的結果寫"


# 測試實際跑到的例外


def source_line(worktree: Path, class_name: str, line: int) -> tuple[str, str] | None:
    """回傳類別的原始檔相對路徑與那一行的內容；找不到原始碼時回傳 None。"""
    for module in source_modules(worktree):
        path = module / SOURCE_ROOT / class_path(class_name)
        if (worktree / path).is_file():
            lines = read_source(worktree / path).splitlines()
            return (path.as_posix(), lines[line - 1].strip()) if 0 < line <= len(lines) else None
    return None


def unexpected_crashes(worktree: Path, test_file: str, records: list[list[str]]) -> list[Crash]:
    """排除刻意丟出的例外，並把同一行造成的合併成一項。

    `records` 每項依序是例外、類別、行號、由專案或 JDK 丟出、測試方法。
    """
    test = read_source(worktree / test_file) if records else ""
    crashes: dict[tuple[str, str], Crash] = {}
    for exception, class_name, line, origin, method in records:
        found = source_line(worktree, class_name, int(line))
        if found is None:
            continue  # 沒有原始碼就無法確認是不是刻意丟出的。
        path, code = found
        thrown = rf"\bthrow\b|\bnew\s+{exception}\b"
        # 測試叫替身丟出的例外，看起來也像是呼叫替身的那一行造成的。
        stubbed = rf"\b(?:thenThrow|doThrow|willThrow|andThrow|throw)\b[\s(]*(?:new\s+)?{exception}\b"
        if origin == "project" and re.search(thrown, code) or re.search(stubbed, test):
            continue
        location = f"{path}:{line}"
        crash = crashes.setdefault(
            (exception, location),
            {"exception": exception, "location": location, "code": code, "tests": []},
        )
        if method not in crash["tests"]:
            crash["tests"].append(method)
    return list(crashes.values())


def crash_decisions(crashes: list[Crash]) -> list[Decision]:
    return [
        {
            "summary": f"「{item['code']}」這一行會丟出 `{item['exception']}`，"
            f"程式沒有刻意檢查。{locked(item['tests'])}",
            "locations": [item["location"]],
        }
        for item in crashes
    ]


# SpotBugs


def analyze(
    project: Path,
    source_file: str,
    target_class: str,
    java_home: Path,
    classpath: str,
    run: RunCommand,
    environment: dict[str, str],
) -> StaticAnalysis:
    """只分析受測類別。無法執行時寫明原因，不擋下已經通過驗證的測試。"""
    try:
        report = run_spotbugs(project, target_class, java_home, classpath, run, environment)
        return {"findings": read_findings(report, source_file, target_class), "problem": None}
    except (ToolNetworkError, ToolDownloadError, JavaEnvironmentError, ET.ParseError, OSError) as error:
        return {"findings": [], "problem": " ".join(str(error).split())[:200]}


def run_spotbugs(
    project: Path,
    target_class: str,
    java_home: Path,
    classpath: str,
    run: RunCommand,
    environment: dict[str, str],
) -> str:
    classes = project / "target/classes"
    binary = classes / class_path(target_class).with_suffix(".class")
    if not binary.is_file():
        raise OSError(f"找不到編譯後的類別：{target_class}")
    # onlyAnalyze 不接受 $* 這種寫法，巢狀類別要逐一列出。
    nested = sorted(binary.parent.glob(f"{binary.stem}$*.class"))
    package = target_class.rpartition(".")[0]
    names = [target_class, *(f"{package}.{file.stem}".lstrip(".") for file in nested)]
    version = SPOTBUGS_VERSION if (jdk_version(java_home) or 0) >= 11 else SPOTBUGS_JAVA_8_VERSION
    with tempfile.TemporaryDirectory(prefix="opencode-spotbugs-") as temporary:
        work = Path(temporary).resolve()
        tool = tool_classpath(
            project,
            SPOTBUGS_DIRECTORY / "pom.xml",
            work,
            java_home,
            run,
            environment,
            f"-Dspotbugs.version={version}",
        )
        auxiliary = work / "auxiliary.txt"
        auxiliary.write_text("\n".join(classpath.split(":")), encoding="utf-8")
        report = work / "report.xml"
        result = run(
            [
                str(java_home / "bin/java"),
                "-cp",
                tool,
                "edu.umd.cs.findbugs.FindBugs2",
                "-medium",
                "-include",
                str(SPOTBUGS_DIRECTORY / "filter.xml"),
                "-onlyAnalyze",
                ",".join(names),
                "-auxclasspathFromFile",
                str(auxiliary),
                "-xml:withMessages",
                "-output",
                str(report),
                str(classes),
            ],
            cwd=work,
            timeout=SPOTBUGS_TIMEOUT_SECONDS,
            env=environment,
        )
        if result.returncode != 0 or not report.is_file():
            raise OSError((result.stdout + result.stderr).strip()[-200:] or "SpotBugs 沒有產生報告")
        return report.read_text(encoding="utf-8")


def read_findings(report: str, source_file: str, target_class: str) -> list[Finding]:
    """同一行只留 SpotBugs 排在最前面的一項，同一種問題寫在多行時合併。"""
    root = ET.fromstring(report)
    instances = []
    for bug in root.iter("BugInstance"):
        owner = bug.find("Class")
        name = owner.get("classname", "") if owner is not None else ""
        source = bug.find("SourceLine")
        line = source.get("start") if source is not None else None
        # 繼承來的程式會指到別的類別，那一行不在這支原始檔。
        place = source.get("classname", "") if source is not None else name
        if name.partition("$")[0] == target_class and place.partition("$")[0] == target_class and line:
            message = bug.findtext("ShortMessage", "")
            instances.append((int(bug.get("rank", "20")), int(line), bug.get("type", ""), message))
    findings: dict[str, Finding] = {}
    lines: set[int] = set()
    for _, number, pattern, message in sorted(instances):
        if number in lines:
            continue
        lines.add(number)
        finding = findings.setdefault(pattern, {"pattern": pattern, "message": message, "locations": []})
        finding["locations"].append(f"{source_file}:{number}")
    return list(findings.values())


def finding_decisions(analysis: StaticAnalysis | None) -> list[Decision]:
    return [
        {
            "summary": f"SpotBugs `{item['pattern']}`：{item['message']}",
            "locations": item["locations"],
        }
        for item in (analysis["findings"] if analysis else [])
    ]
