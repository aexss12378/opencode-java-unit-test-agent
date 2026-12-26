"""在指定 worktree 中驗證單一 Java 型別的候選測試。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import signal
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple, Unpack

from java_environment import (
    ENVIRONMENT_RETRY_DELAYS,
    JavaEnvironment,
    JavaEnvironmentError,
    environment_problem,
    resolve_java,
)
from unit_test_feedback import CONCISE, FeedbackError, concise_result, feedback_mode
from unit_test_brief import read_brief
from unit_test_lint import LintEnvironmentError, LintError, LintResult, lint_test
from unit_test_records import (
    CandidateTests,
    Coverage,
    FailureDetails,
    MutationSummary,
    SurefireFailures,
    Survivor,
    Validation,
    ValidationRecord,
    ValidationResult,
    ValidationStatus,
    WeakTest,
)
from unit_test_rules import (
    check_combinations,
    described_issues,
    rule_problems,
    rule_tests,
)
from unit_test_worktree import (
    GIT_TIMEOUT_SECONDS,
    WorktreeError,
    append_validation,
    brief_file,
    content_hash,
    read_validations,
    resolve_worktree,
    validation_log,
)

MAVEN_TIMEOUT_SECONDS = 600
# 候選測試是 AI 寫的程式，會被實際執行，因此只傳入 Maven 與 JVM 需要的環境變數。
ALLOWED_ENVIRONMENT = {
    "PATH", "HOME", "USER", "LANG", "TMPDIR", "TZ",
    "JAVA_HOME", "JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS",
    "MAVEN_HOME", "M2_HOME", "MAVEN_OPTS", "MAVEN_ARGS", "MAVEN_USER_HOME", "MVNW_REPOURL",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY",
    "SSL_CERT_FILE", "SSL_CERT_DIR",
}
EXTRA_ENVIRONMENT_VARIABLE = "UNIT_TEST_ENV_PASSTHROUGH"
MAXIMUM_ATTEMPTS_VARIABLE = "UNIT_TEST_MAX_ATTEMPTS"
DEFAULT_MAXIMUM_ATTEMPTS = 10
OUTPUT_DIRECTORY = "opencode-unit-test-output"
MAVEN_OUTPUT_TAIL = 2_000
# 下載或網路問題不是候選測試的錯，由工具自行等待後重試，不算進修正次數。
UNCOUNTED_STATUSES = {
    "cancelled",
    "environment-failed",
    "java-environment-failed",
    # 只核對編號，還沒執行測試。
    "rules-not-covered",
}
ASSERTION_PROBLEMS = {
    "missing": "沒有任何斷言，受測程式寫錯也會通過。請驗證具體的值、例外或互動。",
    "constant": "斷言只比較常數或同一個變數，永遠成立。請比較受測程式的實際結果。",
    "not-null-only": "只檢查非 null。請驗證具體的值。",
    "swallowed": "攔截了斷言錯誤，失敗也不會被發現。請移除這個 catch。",
}
MINIMUM_LINE_COVERAGE_PERCENT = 80
# 只在專案沒有指定 JaCoCo 版本時使用。
DEFAULT_JACOCO_VERSION = "0.8.15"
JACOCO_REPORT_GOAL = "org.jacoco:jacoco-maven-plugin:report"
GROOVY_TEST_GOALS = {
    "addTestSources",
    "addTestStubSources",
    "compileTests",
    "generateTestStubs",
    "removeTestStubs",
}
MUTATION_TIMEOUT_SECONDS = 1_200
MUTATION_WORKERS = min(4, os.cpu_count() or 1)
JAVA_TOOLS = Path(__file__).resolve().parent / "java"
MUTATION_HINTS = {
    "界線值": "補一個輸入剛好等於界線值的案例。",
    "相等條件": "補一個相等與一個不相等的案例，並驗證兩者結果不同。",
    "算術運算": "使用會讓兩種運算得到不同結果的數值，並驗證確切結果。",
    "相反運算": "使用會讓兩種運算得到不同結果的數值，並驗證確切結果。",
    "忽略條件": "補一個只有這個條件成立（或不成立）的案例。",
    "取位方式": "改用取位前後會不同的數值，例如第三位小數為 5 以上，並驗證確切結果。",
    "移除呼叫": "驗證這個呼叫確實發生，且參數正確。",
    "無條件執行": "在條件不成立的案例中，驗證這個呼叫沒有發生。",
    "傳入參數": "驗證相依物件收到的確切參數值，不要使用 any() 或 anyString()。",
    "回傳值": "驗證確切的回傳值。",
    "略過呼叫": "補一個會被這個呼叫擋下或改變結果的案例，並驗證確切的例外或結果。",
}

_ACTIVE_PROCESS: subprocess.Popen[str] | None = None
_CANCEL_REQUESTED = False


class RequestError(RuntimeError):
    """可安全回傳給代理的輸入或環境錯誤。"""


@dataclass(frozen=True)
class Target:
    worktree: Path
    relative_worktree: str
    target_class: str
    candidate_class: str
    test_file: str


def cancelled() -> bool:
    return _CANCEL_REQUESTED


def terminate_process(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=5)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def request_cancellation(_signum: int, _frame: object | None) -> None:
    global _CANCEL_REQUESTED
    _CANCEL_REQUESTED = True
    if _ACTIVE_PROCESS is not None:
        terminate_process(_ACTIVE_PROCESS)


def install_signal_handlers() -> None:
    signal.signal(signal.SIGTERM, request_cancellation)
    signal.signal(signal.SIGINT, request_cancellation)


def run_command(
    command: list[str],
    *,
    cwd: Path,
    timeout: int,
    env: dict[str, str] | None,
) -> subprocess.CompletedProcess[str]:
    """`env` 沒有預設值：None 會傳入全部環境變數（包含憑證），執行候選測試時不能用。"""
    global _ACTIVE_PROCESS
    if cancelled():
        return subprocess.CompletedProcess(command, 130, "", "工作已取消")
    try:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        raise RequestError(f"找不到必要指令：{command[0]}") from exc
    _ACTIVE_PROCESS = process
    try:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
            return_code = process.returncode
        except subprocess.TimeoutExpired:
            terminate_process(process)
            stdout, stderr = process.communicate()
            return_code = 124
        if cancelled():
            return_code = 130
            stderr = (stderr + "\n工作已取消").lstrip("\n")
        return subprocess.CompletedProcess(command, return_code, stdout, stderr)
    finally:
        _ACTIVE_PROCESS = None


def child_environment() -> dict[str, str]:
    extra = {
        name.strip()
        for name in os.environ.get(EXTRA_ENVIRONMENT_VARIABLE, "").split(",")
        if name.strip()
    }
    environment = {
        name: value
        for name, value in os.environ.items()
        # proxy 變數慣例上大小寫都有人使用。
        if name in extra or name.upper() in ALLOWED_ENVIRONMENT or name.startswith("LC_")
    }
    return {**environment, "CI": "true", "TERM": "dumb"}


def candidate_path(target_class: str) -> PurePosixPath:
    package, _, simple_name = target_class.rpartition(".")
    return PurePosixPath(
        "src", "test", "java", *package.split("."), f"{simple_name}Test.java"
    )


def load_target(repo: Path, data: dict[str, Any]) -> Target:
    target_class = data["target_class"]
    relative_worktree = data["worktree"]
    test_file = candidate_path(target_class).as_posix()
    return Target(
        worktree=resolve_worktree(repo, relative_worktree),
        relative_worktree=relative_worktree,
        target_class=target_class,
        candidate_class=f"{target_class}Test",
        test_file=test_file,
    )


def validate_test_cases(data: dict[str, Any]) -> list[dict[str, str]]:
    cases: list[dict[str, str]] = data["test_cases"]
    ids = [case["id"] for case in cases]
    if len(ids) != len(set(ids)):
        raise RequestError("測試案例編號不得重複")
    return cases


def validate_candidate(target: Target, data: dict[str, Any]) -> None:
    cases = validate_test_cases(data)
    path = target.worktree.joinpath(*PurePosixPath(target.test_file).parts)
    content = path.read_text(encoding="utf-8")
    missing_ids = [case["id"] for case in cases if case["id"] not in content]
    if missing_ids:
        raise RequestError("候選測試缺少案例編號：" + ", ".join(missing_ids))


def unexpected_changes(target: Target) -> list[str]:
    """列出候選測試檔以外的變更；這些變更可能讓驗證結果失真。"""
    result = run_command(
        ["git", "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all"],
        cwd=target.worktree,
        timeout=GIT_TIMEOUT_SECONDS,
        env=None,
    )
    if result.returncode != 0:
        raise RequestError(f"無法檢查工作樹變更：{result.stderr.strip()[-2_000:]}")
    paths = [entry[3:] for entry in result.stdout.split("\0") if entry]
    return [path for path in paths if path != target.test_file]


def validation_pom(
    project: Path,
    candidate_class: str,
    plugin_versions: dict[tuple[str, str], str] | None = None,
) -> Path:
    source = project / "pom.xml"
    try:
        tree = ET.parse(source)
    except (ET.ParseError, OSError) as exc:
        raise RequestError("無法解析 pom.xml 以隔離候選測試編譯") from exc

    root = tree.getroot()
    namespace = ""
    if root.tag.startswith("{"):
        namespace = root.tag.partition("}")[0] + "}"
        ET.register_namespace("", namespace[1:-1])

    def tag(name: str) -> str:
        return f"{namespace}{name}"

    build = root.find(tag("build"))
    if build is None:
        build = ET.SubElement(root, tag("build"))
    plugins = build.find(tag("plugins"))
    if plugins is None:
        plugins = ET.SubElement(build, tag("plugins"))

    def find_plugin(container: ET.Element | None, group_id: str, artifact_id: str) -> ET.Element | None:
        if container is None:
            return None
        for plugin in container.findall(tag("plugin")):
            group = plugin.findtext(tag("groupId")) or "org.apache.maven.plugins"
            artifact = plugin.findtext(tag("artifactId")) or ""
            if (group.strip(), artifact.strip()) == (group_id, artifact_id):
                return plugin
        return None

    def add_plugin(group_id: str, artifact_id: str) -> ET.Element:
        plugin = ET.SubElement(plugins, tag("plugin"))
        ET.SubElement(plugin, tag("groupId")).text = group_id
        ET.SubElement(plugin, tag("artifactId")).text = artifact_id
        return plugin

    compiler = find_plugin(
        plugins, "org.apache.maven.plugins", "maven-compiler-plugin"
    )
    if compiler is None:
        compiler = add_plugin("org.apache.maven.plugins", "maven-compiler-plugin")

    configuration = compiler.find(tag("configuration"))
    if configuration is None:
        configuration = ET.SubElement(compiler, tag("configuration"))
    for existing in configuration.findall(tag("testIncludes")):
        configuration.remove(existing)
    includes = ET.SubElement(configuration, tag("testIncludes"))
    # 整組重跑時會以逗號分隔多個類別，和 Surefire 的 -Dtest 格式相同。
    for name in candidate_class.split(","):
        ET.SubElement(includes, tag("testInclude")).text = (
            name.replace(".", "/") + ".java"
        )

    # 覆蓋率需要 JaCoCo agent；專案沒有啟用時，只在暫存 pom 補上。
    jacoco = find_plugin(plugins, "org.jacoco", "jacoco-maven-plugin")
    if jacoco is None:
        jacoco = add_plugin("org.jacoco", "jacoco-maven-plugin")
        managed = find_plugin(
            build.find(f"{tag('pluginManagement')}/{tag('plugins')}"),
            "org.jacoco",
            "jacoco-maven-plugin",
        )
        if managed is None or managed.find(tag("version")) is None:
            ET.SubElement(jacoco, tag("version")).text = DEFAULT_JACOCO_VERSION
    if not any(
        (goal.text or "").strip() == "prepare-agent" for goal in jacoco.iter(tag("goal"))
    ):
        executions = jacoco.find(tag("executions"))
        if executions is None:
            executions = ET.SubElement(jacoco, tag("executions"))
        execution = ET.SubElement(executions, tag("execution"))
        ET.SubElement(execution, tag("id")).text = "opencode-prepare-agent"
        goals = ET.SubElement(execution, tag("goals"))
        ET.SubElement(goals, tag("goal")).text = "prepare-agent"

    for (group_id, artifact_id), required in (plugin_versions or {}).items():
        found = find_plugin(plugins, group_id, artifact_id)
        plugin = add_plugin(group_id, artifact_id) if found is None else found
        declared = plugin.find(tag("version"))
        version = ET.SubElement(plugin, tag("version")) if declared is None else declared
        version.text = required

    # 隔離後只編譯候選測試；既有 Groovy 測試依賴的 Java 輔助類別不在其中，不能一起編譯。
    groovy = find_plugin(plugins, "org.codehaus.gmavenplus", "gmavenplus-plugin")
    groovy_executions = groovy.find(tag("executions")) if groovy is not None else None
    if groovy_executions is not None:
        for execution in groovy_executions.findall(tag("execution")):
            groovy_goals = execution.find(tag("goals"))
            if groovy_goals is None:
                continue
            for goal in groovy_goals.findall(tag("goal")):
                if (goal.text or "").strip() in GROOVY_TEST_GOALS:
                    groovy_goals.remove(goal)
            if len(groovy_goals) == 0:
                groovy_executions.remove(execution)

    descriptor, raw_path = tempfile.mkstemp(
        prefix=".opencode-validation-", suffix=".xml", dir=project
    )
    os.close(descriptor)
    path = Path(raw_path)
    try:
        tree.write(path, encoding="utf-8", xml_declaration=True)
    except (OSError, UnicodeError) as exc:
        path.unlink(missing_ok=True)
        raise RequestError("無法建立候選測試的 Maven 隔離設定") from exc
    return path


def clear_maven_outputs(project: Path) -> None:
    target = project / "target"
    if target.exists():
        shutil.rmtree(target)


def run_maven(project: Path, candidate_class: str, java: JavaEnvironment) -> dict[str, Any]:
    pom = validation_pom(project, candidate_class, java.plugin_upgrades)
    try:
        result = run_command(
            [
                str(project / "mvnw"),
                "-B",
                "-f",
                str(pom),
                f"-Dtest={candidate_class}",
                "test",
                JACOCO_REPORT_GOAL,
            ],
            cwd=project,
            timeout=MAVEN_TIMEOUT_SECONDS,
            env={**child_environment(), "JAVA_HOME": str(java.home)},
        )
    finally:
        pom.unlink(missing_ok=True)
    output_lines = result.stdout.splitlines() + result.stderr.splitlines()
    return {
        "command": (
            "./mvnw -B -f <isolated-test-pom> "
            f"-Dtest={candidate_class} test {JACOCO_REPORT_GOAL}"
        ),
        "exit_code": result.returncode,
        "timed_out": result.returncode == 124,
        "maven_errors": "\n".join(line for line in output_lines if "[ERROR]" in line),
        "output": result.stdout + result.stderr,
    }


def run_maven_with_retries(
    target: Target, java: JavaEnvironment
) -> tuple[dict[str, Any], str | None]:
    """環境問題自動重試；回傳最後一次結果，以及仍未排除的環境問題。"""
    for delay in (*ENVIRONMENT_RETRY_DELAYS, None):
        clear_maven_outputs(target.worktree)
        maven = run_maven(target.worktree, target.candidate_class, java)
        if maven["exit_code"] in (0, 124, 130) or surefire_failures(
            target.worktree, target.candidate_class, target.target_class
        )["failures"]:
            return maven, None
        problem = environment_problem(maven["output"])
        if problem is None or delay is None:
            return maven, problem
        time.sleep(delay)
        if cancelled():
            return {**maven, "exit_code": 130}, None
    raise AssertionError("重試迴圈一定會回傳")


def _source_locations(
    stack: str, candidate_class: str, target_class: str
) -> tuple[str | None, str | None]:
    frame_pattern = re.compile(
        r"\bat\s+([A-Za-z_$][\w$\.]*\.[A-Za-z_$][\w$]*)\."
        r"([A-Za-z_$][\w$]*)\(([^():]+):(\d+)\)"
    )
    test_source = None
    target_source = None
    for line in stack.splitlines():
        match = frame_pattern.search(line)
        if match is None:
            continue
        class_name, method, file_name, line_number = match.groups()
        location = f"{class_name}.{method}({file_name}:{line_number})"
        if class_name == candidate_class or class_name.startswith(candidate_class + "$"):
            test_source = test_source or location
        if class_name == target_class or class_name.startswith(target_class + "$"):
            target_source = target_source or location
    return test_source, target_source


def surefire_failures(
    project: Path, candidate_class: str, target_class: str
) -> SurefireFailures:
    """Extract only the compact, agent-relevant details from Surefire XML."""
    failures: list[dict[str, Any]] = []
    report_directory = project / "target/surefire-reports"
    for report in sorted(report_directory.glob("TEST-*.xml")):
        try:
            root = ET.parse(report).getroot()
        except (ET.ParseError, OSError):
            continue
        for testcase in root.iter():
            if testcase.tag.rsplit("}", 1)[-1] != "testcase":
                continue
            class_name = testcase.attrib.get("classname", "")
            if class_name != candidate_class and not class_name.startswith(
                candidate_class + "$"
            ):
                continue
            for detail in testcase:
                kind = detail.tag.rsplit("}", 1)[-1]
                if kind not in ("failure", "error"):
                    continue
                stack = detail.text or ""
                test_source, target_source = _source_locations(
                    stack, candidate_class, target_class
                )
                outputs = {
                    child.tag.rsplit("}", 1)[-1]: child.text or ""
                    for child in testcase
                    if child.tag.rsplit("}", 1)[-1] in ("system-out", "system-err")
                    and (child.text or "")
                }
                item: dict[str, Any] = {
                    "test_class": class_name,
                    "test": testcase.attrib.get("name", ""),
                    "kind": "assertion-failure" if kind == "failure" else "runtime-error",
                    "message": detail.attrib.get("message"),
                    "test_source": test_source,
                }
                if kind == "error":
                    item["exception"] = detail.attrib.get("type", "") or None
                if target_source is not None:
                    item["target_source"] = target_source
                if "system-out" in outputs:
                    item["system_out"] = outputs["system-out"]
                if "system-err" in outputs:
                    item["system_err"] = outputs["system-err"]
                failures.append(item)
    return {"failures": failures}


def surefire_summary(project: Path, candidate_class: str) -> CandidateTests:
    tests = skipped = 0
    reports: list[str] = []
    for report in sorted((project / "target/surefire-reports").glob("TEST-*.xml")):
        try:
            root = ET.parse(report).getroot()
        except (ET.ParseError, OSError) as exc:
            raise RequestError(f"無法解析 Maven 測試報告：{report.name}") from exc
        matched = False
        for case in root.iter():
            if case.tag.rsplit("}", 1)[-1] != "testcase":
                continue
            class_name = case.attrib.get("classname", "")
            if class_name != candidate_class and not class_name.startswith(
                candidate_class + "$"
            ):
                continue
            matched = True
            tests += 1
            skipped += any(child.tag.rsplit("}", 1)[-1] == "skipped" for child in case)
        if matched:
            reports.append(report.name)
    return {
        "class": candidate_class,
        "tests": tests,
        "executed": tests - skipped,
        "skipped": skipped,
        "reports": reports,
    }


def coverage_summary(project: Path, target_class: str) -> Coverage:
    report = project / "target/site/jacoco/jacoco.xml"
    execution_data = project / "target/jacoco.exec"
    if not execution_data.is_file():
        raise RequestError("Maven test 結束，但找不到 target/jacoco.exec")
    if not report.is_file():
        raise RequestError("Maven test 成功，但找不到 target/site/jacoco/jacoco.xml")
    try:
        root = ET.parse(report).getroot()
    except (ET.ParseError, OSError) as exc:
        raise RequestError("無法解析 target/site/jacoco/jacoco.xml") from exc
    target_name = target_class.replace(".", "/")
    target = next(
        (
            node
            for node in root.iter()
            if node.tag.rsplit("}", 1)[-1] == "class"
            and node.attrib.get("name") == target_name
        ),
        None,
    )
    if target is None:
        raise RequestError(f"JaCoCo XML 找不到受測正式類別：{target_class}")
    counter = next(
        (
            node
            for node in target
            if node.tag.rsplit("}", 1)[-1] == "counter"
            and node.attrib.get("type") == "LINE"
        ),
        None,
    )
    if counter is None:
        raise RequestError(f"JaCoCo XML 沒有 {target_class} 的 LINE counter")
    try:
        missed = int(counter.attrib["missed"])
        covered = int(counter.attrib["covered"])
    except (KeyError, ValueError) as exc:
        raise RequestError(f"JaCoCo XML 的 {target_class} LINE counter 無效") from exc
    total = missed + covered
    if total == 0:
        raise RequestError(f"JaCoCo 無法計算 {target_class} 的行覆蓋率")
    package_name = target_name.rpartition("/")[0]
    source_name = target.attrib.get("sourcefilename")
    source = next(
        (
            child
            for package in root.iter()
            if package.tag.rsplit("}", 1)[-1] == "package"
            and package.attrib.get("name") == package_name
            for child in package
            if child.tag.rsplit("}", 1)[-1] == "sourcefile"
            and child.attrib.get("name") == source_name
        ),
        None,
    )
    missed_lines: list[int] = []
    if source is not None:
        try:
            missed_lines = sorted(
                int(line.attrib["nr"])
                for line in source
                if line.tag.rsplit("}", 1)[-1] == "line"
                and int(line.attrib["mi"]) > 0
                and int(line.attrib["ci"]) == 0
            )
        except (KeyError, ValueError) as exc:
            raise RequestError(f"JaCoCo XML 的 {target_class} 行號資料無效") from exc
    percent = covered * 100 / total
    return {
        "target_class": target_class,
        "counter": "LINE",
        "covered": covered,
        "missed": missed,
        "percent": round(percent, 2),
        "minimum_percent": MINIMUM_LINE_COVERAGE_PERCENT,
        "passed": covered * 100 >= MINIMUM_LINE_COVERAGE_PERCENT * total,
        "missed_lines": missed_lines,
        "xml": "target/site/jacoco/jacoco.xml",
        "exec": "target/jacoco.exec",
    }


def maven_test_environment(project: Path, report_name: str) -> tuple[Path, str, Path]:
    """從 Surefire 報告取得剛才執行測試的 JDK、classpath 與對應的測試執行程式，避免再啟動一次 Maven。"""
    try:
        root = ET.parse(project / "target/surefire-reports" / report_name).getroot()
    except (ET.ParseError, OSError) as exc:
        raise RequestError(f"無法解析 Maven 測試報告：{report_name}") from exc
    properties = {
        node.attrib.get("name"): node.attrib.get("value", "")
        for node in root.iter()
        if node.tag.rsplit("}", 1)[-1] == "property"
    }
    java_home = properties.get("java.home")
    classpath = properties.get("surefire.test.class.path")
    if not java_home or not classpath:
        raise RequestError("Surefire 報告沒有 java.home 或測試 classpath")

    entries = [entry for entry in classpath.split(os.pathsep) if entry]

    def find_jar(prefix: str) -> Path | None:
        return next((Path(entry) for entry in entries if Path(entry).name.startswith(prefix)), None)

    runner = JAVA_TOOLS / "MutationTestRunner.java"
    engine = find_jar("junit-platform-engine-")
    if find_jar("junit-platform-launcher-") is not None:
        pass
    elif engine is None:
        # 與 Surefire 相同：沒有 JUnit Platform 時，才以 JUnit 4 執行。
        if find_jar("junit-4.") is None:
            raise RequestError("突變測試只支援 JUnit 4 與 JUnit Platform（JUnit 5 以上）")
        runner = JAVA_TOOLS / "junit4/MutationTestRunner.java"
    else:
        # Surefire 會自行下載與 engine 同版本的 launcher，但不列入測試 classpath。
        version = engine.parent.name
        launcher = (
            engine.parents[2]
            / "junit-platform-launcher"
            / version
            / f"junit-platform-launcher-{version}.jar"
        )
        if not launcher.is_file():
            raise RequestError(f"本機 Maven 儲存庫找不到 junit-platform-launcher {version}")
        entries.append(str(launcher))
    home = Path(java_home)
    if home.name == "jre":
        # Java 8 的 java.home 指向 JDK 內的 jre 目錄。
        home = home.parent
    return home, os.pathsep.join(entries), runner


def run_java_tool(
    java_home: Path, name: str, arguments: list[str], *, cwd: Path, timeout: int
) -> subprocess.CompletedProcess[str]:
    """以受測專案的 JDK 編譯並執行 JAVA_TOOLS 內的工具；Java 8 不能直接執行原始檔。"""
    with tempfile.TemporaryDirectory(prefix="opencode-java-tool-") as output:
        entries = [output]
        # Java 8 的編譯器 API 放在 tools.jar，之後的版本已內建。
        tools_jar = java_home / "lib/tools.jar"
        if tools_jar.is_file():
            entries.append(str(tools_jar))
        classpath = os.pathsep.join(entries)
        compiled = run_command(
            [
                str(java_home / "bin/javac"),
                "-encoding",
                "UTF-8",
                "-cp",
                classpath,
                "-sourcepath",
                str(JAVA_TOOLS),
                "-d",
                output,
                str(JAVA_TOOLS / f"{name}.java"),
            ],
            cwd=cwd,
            timeout=timeout,
            env=child_environment(),
        )
        if compiled.returncode != 0:
            return compiled
        return run_command(
            [str(java_home / "bin/java"), "-cp", classpath, name, *arguments],
            cwd=cwd,
            timeout=timeout,
            env=child_environment(),
        )


def executed_methods(project: Path, reports: list[str]) -> set[str]:
    """Surefire 的案例名稱是方法名稱，參數化測試會再加上參數，例如 `rejects(int)[1]`。"""
    names: set[str] = set()
    for report in reports:
        root = ET.parse(project / "target/surefire-reports" / report).getroot()
        for case in root.iter():
            if case.tag.rsplit("}", 1)[-1] == "testcase":
                match = re.match(r"[\w$]+", case.attrib.get("name", ""))
                if match is not None:
                    names.add(match.group())
    return names


def executed_case_methods(target: Target, reports: list[str]) -> dict[str, list[str]]:
    """每個案例編號標在哪些已執行的測試方法旁；只寫在檔案其他地方的編號不算。"""
    java_home, _, _ = maven_test_environment(target.worktree, reports[0])
    result = run_java_tool(
        java_home,
        "TestCaseLocator",
        [target.test_file],
        cwd=target.worktree,
        timeout=MAVEN_TIMEOUT_SECONDS,
    )
    if result.returncode != 0:
        raise RequestError(f"無法解析候選測試的案例編號：{result.stderr.strip()[-2_000:]}")
    executed = executed_methods(target.worktree, reports)
    located: dict[str, list[str]] = {}
    for line in result.stdout.splitlines():
        case_id, method = line.split("\t")
        if method in executed and method not in located.setdefault(case_id, []):
            located[case_id].append(method)
    return {case_id: methods for case_id, methods in located.items() if methods}


def check_assertions(target: Target, reports: list[str]) -> tuple[int, list[WeakTest]]:
    """回傳有效斷言總數，以及沒有真正驗證行為的測試。"""
    java_home, _, _ = maven_test_environment(target.worktree, reports[0])
    result = run_java_tool(
        java_home,
        "TestAssertionChecker",
        [target.test_file],
        cwd=target.worktree,
        timeout=MAVEN_TIMEOUT_SECONDS,
    )
    if result.returncode != 0:
        raise RequestError(f"無法檢查候選測試的斷言：{result.stderr.strip()[-2_000:]}")
    executed = executed_methods(target.worktree, reports)
    assertions = 0
    weak: list[WeakTest] = []
    for line in result.stdout.splitlines():
        method, number, count, problem = line.split("\t")
        assertions += int(count)
        if problem and method in executed:
            weak.append(
                {"test": method, "line": int(number), "problem": ASSERTION_PROBLEMS[problem]}
            )
    return assertions, weak


def target_source(target: Target) -> str:
    return f"{PurePosixPath('src/main/java', *target.target_class.split('.'))}.java"


def recorded_combinations(target: Target, report_name: str) -> list[dict[str, Any]]:
    """重跑候選測試，取得受測方法實際收到的 enum 與 boolean 參數。"""
    java_home, classpath, runner = maven_test_environment(target.worktree, report_name)
    with tempfile.TemporaryDirectory(prefix="opencode-combinations-") as work:
        result = run_java_tool(
            java_home,
            "CombinationChecker",
            [target_source(target), target.candidate_class, classpath, work, str(runner)],
            cwd=target.worktree,
            timeout=MAVEN_TIMEOUT_SECONDS,
        )
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        detail = result.stderr.strip()[-2_000:]
        raise RequestError(f"組合核對沒有回傳有效結果：{detail}") from exc
    if "error" in report:
        raise RequestError(report["error"])
    methods: list[dict[str, Any]] = report["methods"]
    return methods


class MutationRun(NamedTuple):
    exit_code: int
    summary: MutationSummary
    survivors: list[Survivor]


def run_mutation_tests(target: Target, report_name: str) -> MutationRun:
    java_home, classpath, runner = maven_test_environment(target.worktree, report_name)
    with tempfile.TemporaryDirectory(prefix="opencode-mutation-") as work:
        result = run_java_tool(
            java_home,
            "MutationTester",
            [
                target_source(target),
                target.target_class,
                target.candidate_class,
                classpath,
                work,
                str(MUTATION_WORKERS),
                str(runner),
            ],
            cwd=target.worktree,
            timeout=MUTATION_TIMEOUT_SECONDS,
        )
    if result.returncode in (124, 130):
        nothing: MutationSummary = {"total": 0, "detected": 0, "timed_out": 0, "survived": 0}
        return MutationRun(result.returncode, nothing, [])
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        detail = result.stderr.strip()[-2_000:]
        raise RequestError(f"突變測試沒有回傳有效結果：{detail}") from exc
    if "error" in report:
        raise RequestError(report["error"])
    survivors: list[Survivor] = [
        {
            "id": f"M-{number:02d}",
            "line": survivor["line"],
            "operator": survivor["operator"],
            "original": survivor["original"],
            "mutated": survivor["mutated"],
            "hint": MUTATION_HINTS[survivor["operator"]],
        }
        for number, survivor in enumerate(report["survivors"], start=1)
    ]
    summary: MutationSummary = {
        "total": report["total"],
        "detected": report["killed"] + report["timed_out"],
        "timed_out": report["timed_out"],
        "survived": len(survivors),
    }
    return MutationRun(0, summary, survivors)


def run_lint(target: Target, java: JavaEnvironment) -> LintResult:
    return lint_test(
        target.worktree,
        target.test_file,
        target_source(target),
        java.home,
        java.version,
        run_command,
        child_environment(),
    )


def failure(
    status: ValidationStatus,
    message: str,
    target: Target,
    **extra: Unpack[FailureDetails],
) -> ValidationResult:
    return {
        **extra,
        "status": status,
        "message": message,
        "target_class": target.target_class,
        "test_file": target.test_file,
        "worktree": target.relative_worktree,
    }


def validate(target: Target, data: dict[str, Any]) -> ValidationResult:
    validate_candidate(target, data)
    unexpected = unexpected_changes(target)
    if unexpected:
        return failure(
            "unexpected-file-changes",
            "工作樹有候選測試檔以外的變更，無法信任驗證結果；請停止並回報。",
            target,
            unexpected_files=unexpected,
        )
    try:
        java = resolve_java(target.worktree, run_command)
    except JavaEnvironmentError as exc:
        if cancelled():
            return failure("cancelled", "單元測試工作已取消。", target)
        return failure("java-environment-failed", str(exc), target)
    try:
        lint = run_lint(target, java)
    except LintError as exc:
        if cancelled():
            return failure("cancelled", "單元測試工作已取消。", target)
        if isinstance(exc, LintEnvironmentError):
            return failure(
                "environment-failed",
                f"因下載或網路問題無法取得檢查工具，不是候選測試的錯誤，也不計入修正次數。請停止並回報：{exc}",
                target,
            )
        return failure("validation-tool-failed", str(exc), target)
    if lint.violations:
        return failure(
            "lint-failed",
            f"測試違反 {len(lint.violations)} 條固定規則，請依 lint_violations 修正；尚未執行測試。",
            target,
            lint_violations=lint.violations,
        )
    maven, problem = run_maven_with_retries(target, java)

    validation: Validation = {
        "java": java.summary(),
        "command": maven["command"],
        "exit_code": maven["exit_code"],
        "timed_out": maven["timed_out"],
    }
    if maven["exit_code"] == 130 and cancelled():
        return failure("cancelled", "單元測試工作已取消。", target, validation=validation)
    if maven["timed_out"]:
        return failure("validation-timeout", "Maven 驗證逾時。", target, validation=validation)
    if problem is not None:
        return failure(
            "environment-failed",
            f"Maven 因下載或網路問題無法執行，已自動重試 {len(ENVIRONMENT_RETRY_DELAYS)} 次仍失敗，"
            f"不是候選測試的錯誤，也不計入修正次數。請停止並回報：{problem}",
            target,
            validation=validation,
            maven_output=maven["output"],
        )
    if maven["exit_code"] != 0:
        failures = surefire_failures(
            target.worktree, target.candidate_class, target.target_class
        )
        if failures["failures"]:
            return failure(
                "test-failed",
                "候選測試有失敗案例，請依 surefire_failures 修正。",
                target,
                diagnostic_field="surefire_failures",
                surefire_failures=failures,
            )
        if not maven["maven_errors"]:
            return failure(
                "validation-tool-failed",
                "Maven 失敗，但沒有 Surefire 失敗報告或可用編譯診斷；請停止重試並回報 maven_output。",
                target,
                validation=validation,
                maven_output=maven["output"],
            )
        return failure(
            "maven-failed",
            "Maven 驗證失敗，請依 maven_errors 修正。",
            target,
            validation=validation,
            diagnostic_field="maven_errors",
            maven_errors=maven["maven_errors"],
            maven_output=maven["output"],
        )

    if lint.syntax_error is not None:
        # 編譯得過卻無法檢查時不能放行。
        return failure(
            "validation-tool-failed",
            f"固定規則檢查無法解析測試檔：{lint.syntax_error}",
            target,
            validation=validation,
        )

    summary = surefire_summary(target.worktree, target.candidate_class)
    validation["candidate_tests"] = summary
    if summary["tests"] == 0 or summary["skipped"]:
        return failure(
            "candidate-not-executed",
            f"Maven 成功，但候選測試沒有全部實際執行：找到 {summary['tests']} 個，"
            f"其中 {summary['skipped']} 個被跳過。",
            target,
            validation=validation,
        )
    try:
        case_methods = executed_case_methods(target, summary["reports"])
    except RequestError as exc:
        return failure("validation-tool-failed", str(exc), target, validation=validation)
    missing = [case["id"] for case in data["test_cases"] if case["id"] not in case_methods]
    if missing:
        return failure(
            "test-case-not-executed",
            "這些案例編號沒有標在任何實際執行的測試方法旁：" + ", ".join(missing),
            target,
            validation=validation,
            missing_test_cases=missing,
        )
    brief = data.get("brief")
    validation["rule_tests"] = rule_tests(brief, data, case_methods)
    try:
        validation["assertions"], weak = check_assertions(target, summary["reports"])
    except RequestError as exc:
        return failure("validation-tool-failed", str(exc), target, validation=validation)
    if weak:
        return failure(
            "weak-tests",
            f"{len(weak)} 個測試沒有真正驗證行為，請依 weak_tests 修正。",
            target,
            validation=validation,
            weak_tests=weak,
        )
    try:
        coverage = coverage_summary(target.worktree, target.target_class)
    except RequestError as exc:
        return failure("coverage-report-invalid", str(exc), target, validation=validation)
    validation["coverage"] = coverage
    if not coverage["passed"]:
        return failure(
            "coverage-below-threshold",
            f"目標類別行覆蓋率為 {coverage['percent']:.2f}%，低於 {coverage['minimum_percent']}% 門檻。",
            target,
            validation=validation,
        )

    try:
        validation["combinations"], untested = check_combinations(
            brief,
            recorded_combinations(target, summary["reports"][0]),
            data.get("rule_issues", []),
        )
    except RequestError as exc:
        if cancelled():
            return failure("cancelled", "單元測試工作已取消。", target, validation=validation)
        return failure("validation-tool-failed", str(exc), target, validation=validation)
    if untested and not data.get("combinations_required", True):
        # CI 看不到 AI 對組合的說明，只能列出來給工程師看。
        validation["combinations"]["missing"] = untested
    elif untested:
        return failure(
            "combinations-not-covered",
            "可列舉的組合沒有測完。工具記錄了測試實際傳給受測方法的參數，請補測 missing_combinations。",
            target,
            validation=validation,
            missing_combinations=untested,
        )

    try:
        exit_code, mutation, survivors = run_mutation_tests(target, summary["reports"][0])
    except RequestError as exc:
        return failure("mutation-tool-failed", str(exc), target, validation=validation)
    if exit_code == 130:
        return failure("cancelled", "單元測試工作已取消。", target, validation=validation)
    if exit_code == 124:
        return failure("mutation-timeout", "突變測試逾時。", target, validation=validation)
    validation["mutation"] = mutation
    if survivors:
        return failure(
            "mutation-survived",
            f"故意改壞受測類別 {mutation['total']} 次，其中 {mutation['survived']} 次"
            "候選測試仍全部通過，請依 mutation_survivors 補強；確定測不到的才逐項說明理由。",
            target,
            validation=validation,
            diagnostic_field="mutation_survivors",
            mutation_survivors=survivors,
        )

    return {
        "status": "validation-passed",
        "message": "候選測試已通過 Maven、Surefire、JaCoCo 與突變測試驗證。",
        "target_class": target.target_class,
        "test_file": target.test_file,
        "worktree": target.relative_worktree,
        "validation": validation,
    }


def maximum_attempts() -> int:
    value = os.environ.get(MAXIMUM_ATTEMPTS_VARIABLE, "").strip()
    if not value:
        return DEFAULT_MAXIMUM_ATTEMPTS
    if not value.isdecimal() or int(value) < 1:
        raise RequestError(f"{MAXIMUM_ATTEMPTS_VARIABLE} 必須是大於 0 的整數：{value}")
    return int(value)


def removed_cases(previous: list[ValidationRecord], data: dict[str, Any]) -> list[str]:
    """案例可以修正內容，但不能為了通過驗證而刪掉。"""
    current = {case["id"] for case in data["test_cases"]}
    known = {case_id for record in previous for case_id in record["case_ids"]}
    return sorted(known - current)


def archive_attempt(
    target: Target, attempt: int, test_content: bytes | None, result: ValidationResult
) -> None:
    """保存未精簡的結果與原始輸出，供人工除錯與實驗比較。"""
    directory = validation_log(target.worktree).parent / OUTPUT_DIRECTORY / f"{attempt:03d}"
    directory.mkdir(parents=True, exist_ok=True)
    complete = {key: value for key, value in result.items() if key != "maven_output"}
    (directory / "result.json").write_text(
        json.dumps(complete, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    if "maven_output" in result:
        (directory / "maven.log").write_text(result["maven_output"], encoding="utf-8")
    if test_content is not None:
        (directory / PurePosixPath(target.test_file).name).write_bytes(test_content)
    reports = target.worktree / "target/surefire-reports"
    if reports.is_dir():
        shutil.copytree(reports, directory / "surefire-reports", dirs_exist_ok=True)


def attempt_record(
    attempt: int,
    target: Target,
    data: dict[str, Any],
    test_sha256: str | None,
    result: ValidationResult,
    seconds: float,
) -> ValidationRecord:
    validation = result.get("validation")
    combinations = validation.get("combinations") if validation else None
    record: ValidationRecord = {
        "attempt": attempt,
        "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "seconds": round(seconds, 1),
        "target_class": target.target_class,
        "test_sha256": test_sha256,
        "case_ids": [case["id"] for case in data["test_cases"]],
        "expected": {case["id"]: case["expected"] for case in data["test_cases"]},
        "brief_sha256": data["brief_sha256"],
        "rule_issues": described_issues(data["brief"], data, combinations),
        "feedback_mode": feedback_mode(),
        "status": result["status"],
    }
    if "lint_violations" in result:
        record["lint_rules"] = [item["rule"] for item in result["lint_violations"]]
    if "surefire_failures" in result:
        record["failed_tests"] = len(result["surefire_failures"]["failures"])
    if validation:
        if "candidate_tests" in validation:
            record["tests"] = validation["candidate_tests"]["tests"]
        if "coverage" in validation:
            record["line_coverage_percent"] = validation["coverage"]["percent"]
        if "rule_tests" in validation:
            record["rule_tests"] = validation["rule_tests"]
        if combinations:
            record["combinations"] = combinations
        if "mutation" in validation:
            record["mutation"] = validation["mutation"]
        if "assertions" in validation:
            record["assertions"] = validation["assertions"]
    if "mutation_survivors" in result:
        record["mutation_survivors"] = result["mutation_survivors"]
    return record


def validate_attempt(target: Target, data: dict[str, Any]) -> ValidationResult:
    """執行一次驗證並記錄結果；達到次數上限後不再執行。"""
    maximum = maximum_attempts()
    previous = read_validations(target.worktree)
    used = sum(record["status"] not in UNCOUNTED_STATUSES for record in previous)
    # 不計入修正次數的失敗也要有終點，避免代理無止盡重試。
    if used >= maximum or len(previous) >= 2 * maximum:
        return failure(
            "attempt-limit-reached",
            f"已驗證 {len(previous)} 次，其中 {used} 次計入上限 {maximum} 次；請停止並回報最後一次的失敗原因。",
            target,
            attempts={"used": used, "maximum": maximum, "remaining": 0},
        )

    # 執行前先取雜湊：驗證期間若有人改檔，發布時就會比對不符。
    test_file = target.worktree / target.test_file
    test_content = test_file.read_bytes() if test_file.is_file() else None
    started = time.monotonic()
    removed = removed_cases(previous, data)
    brief_path = brief_file(target.worktree)
    brief = read_brief(target.worktree)
    data = {
        **data,
        "brief": brief,
        "brief_sha256": None if brief is None else content_hash(brief_path),
    }
    missing_rules, unknown_rules = rule_problems(brief, data)
    try:
        if previous and previous[0]["brief_sha256"] != data["brief_sha256"]:
            result = failure(
                "brief-changed",
                "任務單在第一次驗證後被改過，無法信任核對結果；請停止並回報。",
                target,
            )
        elif removed:
            result = failure(
                "test-cases-removed",
                "先前驗證過的案例不得刪除，請補回並修正其內容：" + ", ".join(removed),
                target,
                removed_test_cases=removed,
            )
        elif missing_rules or unknown_rules:
            result = failure(
                "rules-not-covered",
                "還沒執行測試：missing_rules 的規則沒有任何案例以 rule_ids 對應；"
                "unknown_rule_ids 不在任務單內。確實有誤或做不到的規則才寫進 rule_issues。",
                target,
                missing_rules=missing_rules,
                unknown_rule_ids=unknown_rules,
            )
        else:
            result = validate(target, data)
    except (RequestError, WorktreeError, OSError, UnicodeError) as exc:
        status: ValidationStatus = "cancelled" if cancelled() else "validation-failed"
        result = failure(status, str(exc), target)
    if result["status"] not in UNCOUNTED_STATUSES:
        used += 1
    append_validation(
        target.worktree,
        attempt_record(
            used,
            target,
            data,
            None if test_content is None else hashlib.sha256(test_content).hexdigest(),
            result,
            time.monotonic() - started,
        ),
    )
    archive_attempt(target, len(previous) + 1, test_content, result)
    if "maven_output" in result:
        result["maven_output"] = result["maven_output"].strip()[-MAVEN_OUTPUT_TAIL:]
    result["attempts"] = {
        "used": used,
        "maximum": maximum,
        "remaining": maximum - used,
    }
    return result


def main() -> int:
    install_signal_handlers()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    args = parser.parse_args()
    target: Target | None = None
    try:
        mode = feedback_mode()
        repo = Path(args.repo).resolve()
        data = json.load(sys.stdin)
        target = load_target(repo, data)
        validated = validate_attempt(target, data)
        successful = validated["status"] == "validation-passed"
        output = (
            concise_result(validated, target.worktree) if mode == CONCISE else dict(validated)
        )
    except (RequestError, WorktreeError, FeedbackError, OSError, UnicodeError) as exc:
        output = {
            "status": "cancelled" if cancelled() else "validation-failed",
            "message": str(exc),
        }
        if target is not None:
            output.update(
                {
                    "target_class": target.target_class,
                    "test_file": target.test_file,
                    "worktree": target.relative_worktree,
                }
            )
        successful = False
    except Exception as exc:  # noqa: BLE001 - CLI 邊界需回傳結構化錯誤
        output = {"status": "internal-error", "message": str(exc)}
        successful = False
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0 if successful else 3


if __name__ == "__main__":
    raise SystemExit(main())
