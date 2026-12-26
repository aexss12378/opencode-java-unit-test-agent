"""派工前先以空白測試試跑一次建置；專案跑不起來時立刻停止並說明原因，不讓代理白寫。"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

from java_environment import CLASSPATH_GOAL, JavaEnvironment
from maven_layout import candidate_file
from unit_test_feedback import concise_maven_errors, shorten_output
from unit_test_worktree import git_directory, read_record, write_record
from validate_unit_test import (
    RequestError,
    Target,
    cancelled,
    coverage_summary,
    maven_test_environment,
    run_maven_with_retries,
    surefire_summary,
)

RECORD_NAME = "opencode-unit-test-builds.json"
PROBE_NAME = "OpencodeProbe"
JUNIT_5 = "org.junit.jupiter.api.Test"
JUNIT_4 = "org.junit.Test"


def junit_annotation(classpath: str, place: str) -> str:
    """由實際的測試 classpath 判斷框架，包含 parent 和其他套件帶進來的。"""
    names = [Path(entry).name for entry in re.split(r"[:;]", classpath.strip())]
    if any(name.startswith("junit-jupiter-api-") for name in names):
        return JUNIT_5
    if any(re.match(r"junit(?:-dep)?-4\.", name) for name in names):
        return JUNIT_4
    if any(name.startswith("testng-") for name in names):
        raise RequestError(f"{place}使用 TestNG；目前只支援 JUnit 4 與 JUnit 5 以上")
    raise RequestError(
        f"{place}沒有 JUnit，工具不會自行加入相依套件。"
        "請工程師先在 pom.xml 加入 test 範圍的 JUnit（通常也需要 Mockito）並提交，再重新執行"
    )


def probe_source(target: Target, annotation: str | None = None) -> str:
    package = target.candidate_class.rpartition(".")[0]
    header = f"package {package};\n\n" if package else ""
    return (
        f"{header}public class {PROBE_NAME}Test {{\n"
        + (f"    @{annotation}\n" if annotation else "")
        + "    public void runs() {\n    }\n}\n"
    )


def run(target: Target, java: JavaEnvironment, message: str, goals: tuple[str, ...] = ()) -> None:
    maven, problem = run_maven_with_retries(target, java, goals)
    if cancelled():
        raise RequestError("工作已取消")
    if problem is not None:
        raise RequestError(f"下載或網路問題，無法試跑建置：{problem}")
    if maven["timed_out"]:
        raise RequestError(f"{message}：Maven 逾時")
    if maven["exit_code"] != 0:
        errors = maven["maven_errors"]
        detail = (
            concise_maven_errors(errors, target.worktree)
            if errors
            else shorten_output(maven["output"])
        )
        raise RequestError(f"{message}：\n{detail}")


def probe(worktree: Path, module: PurePosixPath, target_class: str, java: JavaEnvironment) -> None:
    package = target_class.rpartition(".")[0]
    probe_class = f"{package}.{PROBE_NAME}".lstrip(".")
    target = Target(
        worktree=worktree,
        relative_worktree=worktree.name,
        target_class=target_class,
        candidate_class=f"{probe_class}Test",
        test_file=candidate_file(module, probe_class).as_posix(),
        module=module,
    )
    place = "專案" if module == PurePosixPath(".") else f"模組 {module} "
    path = worktree / target.test_file
    # 受測類別所在的套件可能還沒有測試目錄；試跑後不留下空目錄以外的東西。
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        # 舊版 maven-compiler-plugin 找不到指定的測試檔時會編譯全部測試，所以先放一個沒有測試的類別。
        path.write_text(probe_source(target), encoding="utf-8")
        with tempfile.TemporaryDirectory(prefix="opencode-probe-") as work:
            output = Path(work) / "classpath.txt"
            run(
                target,
                java,
                f"{place}在還沒加入任何測試時就無法編譯，請先讓專案能以 Maven 建置",
                ("test-compile", CLASSPATH_GOAL, f"-Dmdep.outputFile={output}"),
            )
            annotation = junit_annotation(output.read_text(encoding="utf-8"), place)

        path.write_text(probe_source(target, annotation), encoding="utf-8")
        run(target, java, f"{place}可以編譯，但無法執行一個空白測試")
        summary = surefire_summary(target.project, target.candidate_class)
        if summary["executed"] != 1:
            raise RequestError(f"{place}的 Maven 設定讓測試沒有執行，請檢查 Surefire 設定")
        try:
            coverage_summary(target.project, target_class)
            maven_test_environment(target.project, summary["reports"][0])
        except RequestError as exc:
            raise RequestError(f"{place}可以執行測試，但無法取得驗證需要的資料：{exc}") from exc
    finally:
        path.unlink(missing_ok=True)


def probe_once(
    repo: Path,
    commit: str,
    worktree: Path,
    module: PurePosixPath,
    target_class: str,
    java: JavaEnvironment,
) -> None:
    """同一個提交的同一個模組只試跑一次，後面幾批直接沿用。"""
    path = git_directory(repo, "--git-common-dir") / RECORD_NAME
    record: dict[str, Any] = read_record(path) or {}
    passed = record.get("modules", []) if record.get("commit") == commit else []
    if str(module) in passed:
        return
    probe(worktree, module, target_class, java)
    write_record(path, {"commit": commit, "modules": [*passed, str(module)]})
