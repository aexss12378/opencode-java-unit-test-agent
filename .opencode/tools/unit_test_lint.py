"""以 PMD 和固定規則檢查 AI 寫的測試檔，只看這一支，不檢查專案原有的程式。

規則與修法寫在 `lint/ruleset.xml`。PMD 由受測專案的 Maven 下載，不會改動專案的 pom.xml。
"""

from __future__ import annotations

import json
import re
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from java_environment import (
    ENVIRONMENT_RETRY_DELAYS,
    RunCommand,
    environment_problem,
    maven_command,
)
from unit_test_records import LintViolation

LINT_DIRECTORY = Path(__file__).resolve().parent / "lint"
# 3.1.2 仍可在舊版 Maven Wrapper 與 Java 8 執行。
CLASSPATH_GOAL = "org.apache.maven.plugins:maven-dependency-plugin:3.1.2:build-classpath"
TIMEOUT_SECONDS = 600
# lint/pom.xml 的 PMD 版本認得的最新 Java 語法。
NEWEST_JAVA = 27
# 受測類別符合右邊的規則時，測試不適用左邊的規則；例如受測類別自己讀取目前時間，測試就避不開。
EXEMPTIONS = {
    "ThreadSleep": "ThreadSleep",
    "CurrentTime": "CurrentTime",
    "RandomValue": "RandomValue",
    "ExternalResource": "ExternalResource",
    "BroadException": "TargetThrowsBroadException",
    "InjectMocks": "TargetInjectsFields",
}
TARGET_RULES = {rule for rule in EXEMPTIONS.values() if rule not in EXEMPTIONS}


class LintError(RuntimeError):
    """PMD 無法執行；不是候選測試的錯誤。"""


class LintEnvironmentError(LintError):
    """下載 PMD 時的網路問題。"""


@dataclass(frozen=True)
class LintResult:
    violations: list[LintViolation]
    # 測試檔有語法錯誤時 PMD 無法檢查，由編譯器回報細節。
    syntax_error: str | None = None


def pmd_classpath(
    project: Path, work: Path, java_home: Path, run: RunCommand, environment: dict[str, str]
) -> str:
    output = work / "classpath.txt"
    for delay in (*ENVIRONMENT_RETRY_DELAYS, None):
        result = run(
            [
                maven_command(project),
                "-B",
                "-f",
                str(LINT_DIRECTORY / "pom.xml"),
                CLASSPATH_GOAL,
                f"-Dmdep.outputFile={output}",
            ],
            cwd=project,
            timeout=TIMEOUT_SECONDS,
            env={**environment, "JAVA_HOME": str(java_home)},
        )
        if result.returncode == 0:
            return output.read_text(encoding="utf-8").strip()
        log = result.stdout + "\n" + result.stderr
        problem = environment_problem(log)
        # 124 是逾時、130 是取消，都不重試。
        if result.returncode in (124, 130) or problem is None:
            raise LintError(f"無法取得 PMD：{log.strip()[-2_000:]}")
        if delay is None:
            raise LintEnvironmentError(problem)
        time.sleep(delay)
    raise AssertionError("重試迴圈一定會結束")


def run_pmd(
    files: list[Path],
    work: Path,
    classpath: str,
    java_home: Path,
    java_version: int,
    run: RunCommand,
    environment: dict[str, str],
) -> dict[str, Any]:
    file_list = work / "files.txt"
    file_list.write_text("\n".join(map(str, files)), encoding="utf-8")
    report = work / "report.json"
    result = run(
        [
            str(java_home / "bin/java"),
            "-cp",
            classpath,
            "net.sourceforge.pmd.cli.PmdCli",
            "check",
            "--no-cache",
            "--no-progress",
            "--no-fail-on-violation",
            "--no-fail-on-error",
            # 換成猜不到的字串，測試檔就不能用 NOPMD 註解關掉檢查。
            f"--suppress-marker={uuid.uuid4()}",
            f"--use-version=java-{min(java_version, NEWEST_JAVA)}",
            f"--rulesets={LINT_DIRECTORY / 'ruleset.xml'}",
            f"--file-list={file_list}",
            "--format=json",
            f"--report-file={report}",
        ],
        cwd=work,
        timeout=TIMEOUT_SECONDS,
        env=environment,
    )
    if result.returncode != 0 or not report.is_file():
        raise LintError(f"PMD 執行失敗：{(result.stdout + result.stderr).strip()[-2_000:]}")
    content: dict[str, Any] = json.loads(report.read_text(encoding="utf-8"))
    if content["configurationErrors"]:
        raise LintError(f"PMD 規則設定錯誤：{content['configurationErrors']}")
    return content


def lint_test(
    project: Path,
    test_file: str,
    target_file: str,
    java_home: Path,
    java_version: int,
    run: RunCommand,
    environment: dict[str, str],
) -> LintResult:
    """回傳違反的規則、行號與修法；同一條規則合併成一項。"""
    with tempfile.TemporaryDirectory(prefix="opencode-lint-") as temporary:
        work = Path(temporary).resolve()
        # 檢查副本，並把 @SuppressWarnings 換成無作用的註記，行號不變。
        test = work / "test" / Path(test_file).name
        test.parent.mkdir()
        source = (project / test_file).read_text(encoding="utf-8")
        test.write_text(
            re.sub(r"\bSuppressWarnings\b", "IgnoredWarnings", source), encoding="utf-8"
        )
        target = project / target_file
        files = [test, *([target] if target.is_file() else [])]
        classpath = pmd_classpath(project, work, java_home, run, environment)
        report = run_pmd(files, work, classpath, java_home, java_version, run, environment)

        def is_test(item: dict[str, Any]) -> bool:
            return Path(item["filename"]).name == test.name

        # 受測類別無法解析時不放寬任何規則。
        error = next((item for item in report["processingErrors"] if is_test(item)), None)
        if error is not None:
            return LintResult([], error["message"])
        found: dict[str, LintViolation] = {}
        target_rules: set[str] = set()
        for item in report["files"]:
            for violation in item["violations"]:
                rule = violation["rule"]
                if not is_test(item):
                    target_rules.add(rule)
                elif rule not in TARGET_RULES:
                    entry = found.setdefault(
                        rule, {"rule": rule, "lines": [], "fix": violation["description"]}
                    )
                    if violation["beginline"] not in entry["lines"]:
                        entry["lines"].append(violation["beginline"])
    return LintResult(
        [entry for rule, entry in found.items() if EXEMPTIONS.get(rule) not in target_rules]
    )
