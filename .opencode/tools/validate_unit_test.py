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
    maven_command,
    resolve_java,
)
from maven_isolation import MODIFIED_POM_MARKER, isolated_build
from maven_layout import (
    ROOT,
    SOURCE_ROOT,
    build_root,
    class_path,
    find_module,
    python_codec,
    candidate_file,
)
from unit_test_feedback import CONCISE, FeedbackError, concise_result, feedback_mode
from unit_test_brief import read_brief
from unit_test_lint import LintEnvironmentError, LintError, LintResult, lint_test
from unit_test_mutation import (
    MutationError,
    MutationNetworkError,
    MutationRun,
    branching_methods,
    run_mutation_tests,
)
from unit_test_records import (
    CandidateTests,
    Coverage,
    Crash,
    FailureDetails,
    SurefireFailures,
    Validation,
    ValidationRecord,
    ValidationResult,
    ValidationStatus,
)
from unit_test_rules import (
    check_combinations,
    described_issues,
    rule_problems,
    rule_tests,
)
from unit_test_suspicions import unexpected_crashes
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
# 多模組要連相依的模組一起編譯。
REACTOR_TIMEOUT_SECONDS = 1_800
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
# target/ 裡只由正式程式產生的內容；generated-sources 改變時 Maven 會重編，所以一起核對。
COMPILED_OUTPUTS = ("classes", "generated-sources", "maven-status")
BUILD_RECORD = "opencode-unit-test-build.sha256"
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
MINIMUM_LINE_COVERAGE_PERCENT = 80
JACOCO_XML = "target/site/jacoco/jacoco.xml"
JAVA_TOOLS = Path(__file__).resolve().parent / "java"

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
    module: PurePosixPath = ROOT

    @property
    def project(self) -> Path:
        """受測類別所在模組的目錄；建置產物都在這裡。"""
        return self.worktree / self.module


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
    allow_cancelled: bool = False,
) -> subprocess.CompletedProcess[str]:
    """`env` 沒有預設值：None 會傳入全部環境變數（包含憑證），執行候選測試時不能用。

    取消後仍要執行的清理工作，才使用 `allow_cancelled`。
    """
    global _ACTIVE_PROCESS
    if cancelled() and not allow_cancelled:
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
        if cancelled() and not allow_cancelled:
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


def candidate_path(repo: Path, target_class: str) -> PurePosixPath:
    return candidate_file(find_module(repo, target_class), target_class)


def load_target(repo: Path, data: dict[str, Any]) -> Target:
    target_class = data["target_class"]
    relative_worktree = data["worktree"]
    worktree = resolve_worktree(repo, relative_worktree)
    module = find_module(worktree, target_class)
    test_file = candidate_file(module, target_class).as_posix()
    return Target(
        worktree=worktree,
        relative_worktree=relative_worktree,
        target_class=target_class,
        candidate_class=f"{target_class}Test",
        test_file=test_file,
        module=module,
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
    return [
        path
        for path in paths
        if path != target.test_file
        and not is_build_output(target.worktree, path)
        and not restore_modified_pom(target.worktree, path)
    ]


def is_build_output(worktree: Path, path: str) -> bool:
    """專案的 .gitignore 沒有排除 target/ 時，前一次驗證的產物不算代理的變更。"""
    parts = PurePosixPath(path).parts
    return "target" in parts and (
        worktree.joinpath(*parts[: parts.index("target")], "pom.xml").is_file()
    )


def restore_modified_pom(worktree: Path, path: str) -> bool:
    """上次驗證被強制中止時，還原當時暫時改過的 pom.xml。"""
    file = worktree / path
    if file.name != "pom.xml" or not file.is_file() or MODIFIED_POM_MARKER not in file.read_text(
        "utf-8", "replace"
    ):
        return False
    result = run_command(
        ["git", "checkout", "--quiet", "HEAD", "--", path],
        cwd=worktree,
        timeout=GIT_TIMEOUT_SECONDS,
        env=None,
    )
    return result.returncode == 0


def clear_maven_outputs(project: Path) -> None:
    target = project / "target"
    if target.exists():
        shutil.rmtree(target)


def compiled_digest(project: Path, java: JavaEnvironment) -> str:
    digest = hashlib.sha256(str(java.home).encode())
    for name in COMPILED_OUTPUTS:
        for path in sorted((project / "target" / name).rglob("*")):
            if path.is_file():
                digest.update(f"\0{path.relative_to(project).as_posix()}\0".encode())
                digest.update(path.read_bytes())
    return digest.hexdigest()


def keep_compiled_outputs(target: Target, java: JavaEnvironment, record: Path | None) -> bool:
    """沿用上一次編譯好的正式程式，只清掉測試的產物；內容和上次不同時全部清掉重編。

    驗證期間正式程式不能改，不必每次重編。`record` 是上次的摘要，沒有指定就一律重編。
    """
    if (
        record is None
        or not record.is_file()
        or not (target.project / "target/classes").is_dir()
        or record.read_text(encoding="utf-8") != compiled_digest(target.project, java)
    ):
        clear_maven_outputs(target.project)
        return False
    for path in (target.project / "target").iterdir():
        if path.name in COMPILED_OUTPUTS:
            continue
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
    return True


def run_maven(
    worktree: Path,
    candidate_class: str,
    java: JavaEnvironment,
    module: PurePosixPath = ROOT,
    goals: tuple[str, ...] = (),
) -> dict[str, Any]:
    """預設執行候選測試並產生覆蓋率報告；`goals` 可改成其他 Maven 目標。"""
    goals = goals or ("test", java.jacoco_report_goal)
    with isolated_build(worktree, module, candidate_class, java) as (directory, selection):
        command = [
            *maven_command(directory),
            "-B",
            *selection,
            f"-Dtest={candidate_class}",
            # 專案可能以屬性略過測試、忽略失敗或關掉覆蓋率。
            "-DskipTests=false",
            "-Dmaven.test.skip=false",
            "-Dmaven.test.failure.ignore=false",
            "-Djacoco.skip=false",
            *goals,
        ]
        result = run_command(
            command,
            cwd=directory,
            timeout=MAVEN_TIMEOUT_SECONDS if module == ROOT else REACTOR_TIMEOUT_SECONDS,
            env={**child_environment(), "JAVA_HOME": str(java.home)},
        )
    output_lines = result.stdout.splitlines() + result.stderr.splitlines()
    return {
        "command": " ".join(command).replace(f"{worktree}/", "./"),
        "exit_code": result.returncode,
        "timed_out": result.returncode == 124,
        "maven_errors": "\n".join(line for line in output_lines if "[ERROR]" in line),
        "output": result.stdout + result.stderr,
    }


def run_maven_with_retries(
    target: Target,
    java: JavaEnvironment,
    goals: tuple[str, ...] = (),
    build_record: Path | None = None,
) -> tuple[dict[str, Any], str | None]:
    """環境問題自動重試；回傳最後一次結果，以及仍未排除的環境問題。"""

    def attempt() -> tuple[dict[str, Any], bool]:
        result = run_maven(target.worktree, target.candidate_class, java, target.module, goals)
        return result, result["exit_code"] in (0, 124, 130) or bool(
            surefire_failures(target.project, target.candidate_class, target.target_class)["failures"]
        )

    for delay in (*ENVIRONMENT_RETRY_DELAYS, None):
        reused = keep_compiled_outputs(target, java, build_record)
        maven, finished = attempt()
        if reused and not finished and PurePosixPath(target.test_file).name not in maven["maven_errors"]:
            # 不是測試檔編譯失敗，可能是沿用編譯結果造成的，全部重編再判斷。
            clear_maven_outputs(target.project)
            maven, finished = attempt()
        if build_record is not None and (target.project / "target/classes").is_dir():
            build_record.write_text(compiled_digest(target.project, java), encoding="utf-8")
        if finished:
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


def _root_cause(stack: str, project: Path) -> dict[str, Any] | None:
    """最底層的原因，以及它經過的專案程式；例如靜態初始化失敗時，外層例外沒有寫原因。"""
    sections = re.split(r"^\s*Caused by: ", stack, flags=re.MULTILINE)[1:]
    # JUnit 印過的例外只會寫 CIRCULAR REFERENCE，內容在前一段。
    sections = [section for section in sections if not section.startswith("[CIRCULAR REFERENCE")]
    if not sections:
        return None
    exception, *lines = sections[-1].splitlines()
    frames = []
    for line in lines:
        match = re.match(r"\s*at (?:[^/()]*/)*([\w$.]+)\.[\w$<>]+\([^():]+:\d+\)", line)
        binary = match and project / "target/classes" / f"{match[1].replace('.', '/')}.class"
        if binary and binary.is_file():
            frames.append(line.strip().removeprefix("at "))
    return {"exception": exception.strip(), "project_frames": list(dict.fromkeys(frames))}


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
                cause = _root_cause(stack, project)
                if cause is not None:
                    item["cause"] = cause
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
    report = project / JACOCO_XML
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
        "xml": JACOCO_XML,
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

    runner = JAVA_TOOLS / "CandidateTestRunner.java"
    engine = find_jar("junit-platform-engine-")
    if find_jar("junit-platform-launcher-") is not None:
        pass
    elif engine is None:
        # 與 Surefire 相同：沒有 JUnit Platform 時，才以 JUnit 4 執行。
        if find_jar("junit-4.") is None:
            raise RequestError("驗證只支援 JUnit 4 與 JUnit Platform（JUnit 5 以上）")
        runner = JAVA_TOOLS / "junit4/CandidateTestRunner.java"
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
    java_home: Path,
    name: str,
    arguments: list[str],
    *,
    cwd: Path,
    timeout: int,
    source_encoding: str = "UTF-8",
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
            [
                str(java_home / "bin/java"),
                f"-Dopencode.sourceEncoding={source_encoding}",
                "-cp",
                classpath,
                name,
                *arguments,
            ],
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
    java_home, _, _ = maven_test_environment(target.project, reports[0])
    result = run_java_tool(
        java_home,
        "TestCaseLocator",
        [target.test_file],
        cwd=target.worktree,
        timeout=MAVEN_TIMEOUT_SECONDS,
    )
    if result.returncode != 0:
        raise RequestError(f"無法解析候選測試的案例編號：{result.stderr.strip()[-2_000:]}")
    executed = executed_methods(target.project, reports)
    located: dict[str, list[str]] = {}
    for line in result.stdout.splitlines():
        case_id, method = line.split("\t")
        if method in executed and method not in located.setdefault(case_id, []):
            located[case_id].append(method)
    return {case_id: methods for case_id, methods in located.items() if methods}


def target_source(target: Target) -> str:
    return (target.module / SOURCE_ROOT / class_path(target.target_class)).as_posix()


class Recorded(NamedTuple):
    methods: list[dict[str, Any]]
    crashes: list[Crash]


def recorded_combinations(
    target: Target, report_name: str, source_encoding: str = "UTF-8"
) -> Recorded:
    """重跑候選測試，取得受測方法實際收到的 enum 與 boolean 參數、物件的狀態，以及漏出來的例外。"""
    java_home, classpath, runner = maven_test_environment(target.project, report_name)
    with tempfile.TemporaryDirectory(prefix="opencode-combinations-") as work:
        result = run_java_tool(
            java_home,
            "CombinationChecker",
            [
                target_source(target),
                target.candidate_class,
                classpath,
                work,
                str(runner),
                str(JAVA_TOOLS / "Recorder.java"),
            ],
            cwd=target.worktree,
            timeout=MAVEN_TIMEOUT_SECONDS,
            source_encoding=source_encoding,
        )
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        detail = result.stderr.strip()[-2_000:]
        raise RequestError(f"組合核對沒有回傳有效結果：{detail}") from exc
    if "error" in report:
        raise RequestError(report["error"])
    return Recorded(
        report["methods"], unexpected_crashes(target.worktree, target.test_file, report["crashes"])
    )


def run_mutation(
    target: Target, report_name: str, source_encoding: str = "UTF-8"
) -> MutationRun:
    java_home, classpath, runner = maven_test_environment(target.project, report_name)
    return run_mutation_tests(
        target.worktree,
        target.project,
        target_source(target),
        target.target_class,
        target.candidate_class,
        java_home,
        classpath,
        runner,
        branching_methods(target.project / JACOCO_XML, target.target_class),
        run_command,
        child_environment(),
        source_encoding,
    )


def run_lint(target: Target, java: JavaEnvironment) -> LintResult:
    result = lint_test(
        build_root(target.worktree, target.module),
        str(target.worktree / target.test_file),
        str(target.worktree / target_source(target)),
        java.home,
        java.version,
        run_command,
        child_environment(),
    )
    encoding = java.settings.source_encoding
    content = (target.worktree / target.test_file).read_text(encoding="utf-8")
    lines = [n for n, line in enumerate(content.splitlines(), start=1) if not line.isascii()]
    if lines and python_codec(encoding) != "utf-8":
        result.violations.append(
            {
                "rule": "NonAsciiText",
                "lines": lines,
                "fix": f"專案以 {encoding} 編譯，測試檔是 UTF-8，中文會變成亂碼。"
                "字串裡的中文改寫成 \\uXXXX，註解與名稱改用英文。",
            }
        )
    return result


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
        java = resolve_java(target.worktree, run_command, target.module)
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
    maven, problem = run_maven_with_retries(target, java, build_record=data.get("build_record"))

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
            target.project, target.candidate_class, target.target_class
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

    summary = surefire_summary(target.project, target.candidate_class)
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
        coverage = coverage_summary(target.project, target.target_class)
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
        recorded = recorded_combinations(
            target, summary["reports"][0], java.settings.source_encoding
        )
        validation["crashes"] = recorded.crashes
        validation["combinations"], untested = check_combinations(
            brief, recorded.methods, data.get("rule_issues", [])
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
            "可列舉的組合或物件狀態沒有測完。工具記錄了測試實際傳給受測方法的值，請補測 missing_combinations。",
            target,
            validation=validation,
            missing_combinations=untested,
        )

    try:
        exit_code, mutation, survivors = run_mutation(
            target, summary["reports"][0], java.settings.source_encoding
        )
    except (RequestError, MutationError) as exc:
        if cancelled():
            return failure("cancelled", "單元測試工作已取消。", target, validation=validation)
        if isinstance(exc, MutationNetworkError):
            return failure(
                "environment-failed",
                f"因下載或網路問題無法取得突變測試工具，不是候選測試的錯誤，也不計入修正次數。請停止並回報：{exc}",
                target,
                validation=validation,
            )
        return failure("mutation-tool-failed", str(exc), target, validation=validation)
    if exit_code == 130 or cancelled():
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
    reports = target.project / "target/surefire-reports"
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
        if "crashes" in validation:
            record["crashes"] = validation["crashes"]
        if "mutation" in validation:
            record["mutation"] = validation["mutation"]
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
        "build_record": validation_log(target.worktree).with_name(BUILD_RECORD),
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
