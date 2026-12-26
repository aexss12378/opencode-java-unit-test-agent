"""找出 Javadoc 流程要編譯哪些 Maven 專案，並確認只改 Javadoc 之後仍能編譯。

一個 repo 可能有好幾個各自獨立的 Maven 專案，多模組則要從最上層一起編譯。
模組位置與建置目錄的判斷和單元測試流程共用 `maven_layout.py`。
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path, PurePosixPath

from java_environment import (
    ENVIRONMENT_RETRY_DELAYS,
    JavaEnvironment,
    JavaEnvironmentError,
    RunCommand,
    environment_problem,
    maven_command,
    resolve_java,
)
from javadoc_records import Build, CommandRun, FailedFile
from maven_layout import (
    SOURCE_ROOT,
    LayoutError,
    build_root,
    reactor,
    source_modules,
)

TIMEOUT_SECONDS = 900
# 自己宣告 Java 版本的模組，可能和建置目錄的 pom.xml 不同。
DECLARES_JAVA = re.compile(r"maven\.compiler\.|java\.version|<(?:release|source|target)>|<parent>")


class BuildError(RuntimeError):
    """這個專案無法編譯；訊息可安全回傳給代理。"""


def module_of(path: str) -> PurePosixPath:
    """路徑裡第一個 src/main/java 之前就是模組；`.` 是專案根目錄。"""
    parts = PurePosixPath(path).parts
    size = len(SOURCE_ROOT.parts)
    for index in range(len(parts) - size):
        if parts[index : index + size] == SOURCE_ROOT.parts:
            return PurePosixPath(*parts[:index])
    raise LayoutError(f"不是 Maven 的正式原始碼：{path}")


def choose_java(root: Path, modules: list[PurePosixPath], run: RunCommand) -> JavaEnvironment:
    """整個建置只用一個 JDK，所以取各模組宣告的最高版本。"""
    environments = [resolve_java(root, run)]
    for module in modules:
        pom = root / module / "pom.xml"
        if module != PurePosixPath(".") and DECLARES_JAVA.search(pom.read_text("utf-8", "replace")):
            environments.append(resolve_java(root, run, module))
    declared = [item for item in environments if item.required is not None]
    return max(declared or environments, key=lambda item: item.version)


def compile_build(
    worktree: Path, build: Build, modules: list[str], run: RunCommand, *, javadoc: bool
) -> list[CommandRun]:
    """編譯這些模組與相依的模組；`javadoc` 決定要不要接著執行 maven-javadoc-plugin。"""
    root = worktree / build["directory"]
    maven = maven_command(root)
    shown = [name.replace(f"{worktree}/", "./") for name in maven]
    selected = [] if build["modules"] == ["."] else ["-pl", ",".join(modules), "-am"]
    place = "" if build["directory"] == "." else f"（在 {build['directory']}）"
    commands: list[CommandRun] = []
    # javadoc:javadoc 要和 compile 一起執行，多模組才找得到彼此的類別。
    for name, goals in (("compile", ["compile"]), ("javadoc", ["compile", "javadoc:javadoc"])):
        if name == "javadoc" and not javadoc:
            continue
        arguments = ["-B", "-DskipTests", *selected, *goals]
        for delay in (*ENVIRONMENT_RETRY_DELAYS, None):
            result = run(
                [*maven, *arguments],
                cwd=root,
                timeout=TIMEOUT_SECONDS,
                env={**os.environ, "JAVA_HOME": build["java_home"]},
            )
            output = (result.stdout + result.stderr).strip()
            if result.returncode == 0 or delay is None or not environment_problem(output):
                break
            time.sleep(delay)
        if result.returncode != 0:
            step = "編譯" if name == "compile" else "Javadoc 檢查"
            raise BuildError(f"Maven {step}失敗{place}：{output[-4_000:]}")
        commands.append(
            {
                "name": name,
                "command": " ".join([*shown, *arguments]) + place,
                "output": output[-2_000:],
            }
        )
    return commands


def find_builds(
    worktree: Path, files: list[str], run: RunCommand
) -> tuple[list[Build], list[JavaEnvironment], list[FailedFile]]:
    """回傳能處理的 Maven 專案，以及不能處理的檔案與原因。

    派工前先編譯一次：原本就編譯不過的專案，寫完 Javadoc 也無法驗證。
    """
    by_module: dict[PurePosixPath, list[str]] = {}
    for path in files:
        by_module.setdefault(module_of(path), []).append(path)
    skipped: list[FailedFile] = []
    by_root: dict[Path, list[PurePosixPath]] = {}

    def skip(modules: list[PurePosixPath], reason: str) -> None:
        skipped.extend({"path": path, "reason": reason} for item in modules for path in by_module[item])

    for module in by_module:
        try:
            by_root.setdefault(build_root(worktree, module), []).append(module)
        except LayoutError as error:
            skip([module], str(error))

    builds: list[Build] = []
    environments: list[JavaEnvironment] = []
    for root, modules in sorted(by_root.items()):
        relative = [
            PurePosixPath((worktree / module).resolve().relative_to(root).as_posix())
            for module in modules
        ]
        try:
            java = choose_java(root, relative, run)
            build: Build = {
                "directory": root.relative_to(worktree.resolve()).as_posix(),
                "modules": [str(module) for module in relative],
                "java_home": str(java.home),
                "java_note": java.summary().get("note", ""),
                "javadoc": any(
                    "maven-javadoc-plugin" in (item / "pom.xml").read_text("utf-8", "replace")
                    for item in reactor(root)
                ),
            }
            # 原本就有錯的 Javadoc 正是這個流程要修的，所以這裡只編譯。
            compile_build(worktree, build, build["modules"], run, javadoc=False)
        except (BuildError, LayoutError, JavaEnvironmentError) as error:
            skip(modules, str(error))
            continue
        builds.append(build)
        environments.append(java)
    return builds, environments, skipped


def verify_builds(
    worktree: Path, builds: list[Build], changed: list[str], run: RunCommand
) -> list[CommandRun]:
    """只重新編譯有改到檔案的模組。"""
    modules = {(worktree / module_of(path)).resolve() for path in changed}
    commands: list[CommandRun] = []
    for build in builds:
        root = (worktree / build["directory"]).resolve()
        selected = [module for module in build["modules"] if (root / module).resolve() in modules]
        if selected:
            commands += compile_build(worktree, build, selected, run, javadoc=build["javadoc"])
    return commands


def project_files(worktree: Path, tracked: list[str]) -> list[str]:
    """只留專案自己的模組；src/test 裡的範例專案、建置產物都不算。"""
    modules = set(source_modules(worktree))
    return [
        path
        for path in tracked
        if path.endswith(".java")
        and re.search(rf"(?:^|/){SOURCE_ROOT}/", path)
        and module_of(path) in modules
    ]
