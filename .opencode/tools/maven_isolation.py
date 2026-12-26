"""暫時調整 pom.xml，讓 Maven 只編譯並執行候選測試；結束後專案的 pom.xml 維持原樣。

單一模組用另存的暫存 pom。多模組必須由上層一起建置，Maven 只認得各模組原本的 pom.xml，
因此在獨立的工作樹裡暫時改寫，執行完立刻還原。
"""

from __future__ import annotations

import os
import re
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from java_environment import JACOCO_PLUGIN, SUREFIRE_PLUGIN, JavaEnvironment
from maven_layout import TEST_ROOT, LayoutError, build_root, reactor

# 寫在暫時改過的 pom.xml，工具被強制中止時才認得出來並還原。
MODIFIED_POM_MARKER = "opencode-unit-test-validation"
COMPILER_PLUGIN = ("org.apache.maven.plugins", "maven-compiler-plugin")
GROOVY_PLUGIN = ("org.codehaus.gmavenplus", "gmavenplus-plugin")
GROOVY_TEST_GOALS = {
    "addTestSources",
    "addTestStubSources",
    "compileTests",
    "generateTestStubs",
    "removeTestStubs",
}


class Pom:
    def __init__(self, path: Path) -> None:
        try:
            self.tree = ET.parse(path)
        except (ET.ParseError, OSError) as exc:
            raise LayoutError(f"無法解析 {path.name} 以隔離候選測試編譯") from exc
        root = self.tree.getroot()
        self.namespace = ""
        if root.tag.startswith("{"):
            self.namespace = root.tag.partition("}")[0] + "}"
            ET.register_namespace("", self.namespace[1:-1])
        root.append(ET.Comment(MODIFIED_POM_MARKER))
        self.build = self.ensure(root, "build")
        self.plugins = self.ensure(self.build, "plugins")

    def tag(self, name: str) -> str:
        return f"{self.namespace}{name}"

    def ensure(self, parent: ET.Element, name: str) -> ET.Element:
        found = parent.find(self.tag(name))
        return ET.SubElement(parent, self.tag(name)) if found is None else found

    def set(self, parent: ET.Element, name: str, value: str) -> None:
        self.ensure(parent, name).text = value

    def find_plugin(
        self, container: ET.Element | None, identity: tuple[str, str]
    ) -> ET.Element | None:
        for plugin in container.findall(self.tag("plugin")) if container is not None else ():
            group = plugin.findtext(self.tag("groupId")) or "org.apache.maven.plugins"
            artifact = plugin.findtext(self.tag("artifactId")) or ""
            if (group.strip(), artifact.strip()) == identity:
                return plugin
        return None

    def plugin(self, identity: tuple[str, str]) -> ET.Element:
        found = self.find_plugin(self.plugins, identity)
        if found is None:
            found = ET.SubElement(self.plugins, self.tag("plugin"))
            self.set(found, "groupId", identity[0])
            self.set(found, "artifactId", identity[1])
        return found

    def execution(self, plugin: ET.Element, name: str) -> ET.Element:
        executions = self.ensure(plugin, "executions")
        for execution in executions.findall(self.tag("execution")):
            if (execution.findtext(self.tag("id")) or "").strip() == name:
                return execution
        execution = ET.SubElement(executions, self.tag("execution"))
        self.set(execution, "id", name)
        return execution

    def compile_only(self, includes: list[str]) -> None:
        configuration = self.ensure(self.plugin(COMPILER_PLUGIN), "configuration")
        for existing in configuration.findall(self.tag("testIncludes")):
            configuration.remove(existing)
        container = ET.SubElement(configuration, self.tag("testIncludes"))
        for include in includes:
            ET.SubElement(container, self.tag("testInclude")).text = include
        self.skip_groovy_tests()

    def compile_no_tests(self) -> None:
        """不用 testIncludes：舊版 maven-compiler-plugin 找不到符合的檔案時會編譯全部測試。"""
        configuration = self.ensure(self.plugin(COMPILER_PLUGIN), "configuration")
        self.ensure(configuration, "skip").text = "true"
        self.skip_groovy_tests()

    def skip_groovy_tests(self) -> None:
        """既有 Groovy 測試依賴的 Java 輔助類別沒有編譯，因此 Groovy 測試也不能編譯。"""
        groovy = self.find_plugin(self.plugins, GROOVY_PLUGIN)
        executions = groovy.find(self.tag("executions")) if groovy is not None else None
        for execution in executions.findall(self.tag("execution")) if executions is not None else ():
            goals = execution.find(self.tag("goals"))
            if executions is None or goals is None:
                continue
            for goal in goals.findall(self.tag("goal")):
                if (goal.text or "").strip() in GROOVY_TEST_GOALS:
                    goals.remove(goal)
            if len(goals) == 0:
                executions.remove(execution)

    def measure_coverage(self, java: JavaEnvironment) -> None:
        """覆蓋率需要 JaCoCo agent；專案沒有啟用時補上。"""
        jacoco = self.plugin(JACOCO_PLUGIN)
        self.set(jacoco, "version", java.jacoco_version)
        if not any(
            (goal.text or "").strip() == "prepare-agent"
            for goal in jacoco.iter(self.tag("goal"))
        ):
            goals = self.ensure(self.execution(jacoco, "opencode-prepare-agent"), "goals")
            ET.SubElement(goals, self.tag("goal")).text = "prepare-agent"

    def run_tests(self, java: JavaEnvironment) -> None:
        for identity, version in java.plugin_upgrades.items():
            self.set(self.plugin(identity), "version", version)
        # 寫在執行層級，才能蓋過專案在任何層級的設定。
        execution = self.execution(self.plugin(SUREFIRE_PLUGIN), "default-test")
        configuration = self.ensure(execution, "configuration")
        for name, value in java.settings.surefire.items():
            self.set(configuration, name, value)


def target_pom(directory: Path, candidate_class: str, java: JavaEnvironment) -> Pom:
    pom = Pom(directory / "pom.xml")
    # 整組重跑時會以逗號分隔多個類別，和 Surefire 的 -Dtest 格式相同。
    pom.compile_only([f"{name.replace('.', '/')}.java" for name in candidate_class.split(",")])
    pom.measure_coverage(java)
    pom.run_tests(java)
    return pom


@contextmanager
def separate_pom(directory: Path, pom: Pom) -> Iterator[Path]:
    descriptor, raw_path = tempfile.mkstemp(
        prefix=".opencode-validation-", suffix=".xml", dir=directory
    )
    os.close(descriptor)
    path = Path(raw_path)
    try:
        pom.tree.write(path, encoding="utf-8", xml_declaration=True)
        yield path
    finally:
        path.unlink(missing_ok=True)


@contextmanager
def replaced_poms(poms: dict[Path, Pom]) -> Iterator[None]:
    originals = {path: path.read_bytes() for path in poms}
    try:
        for path, pom in poms.items():
            pom.tree.write(path, encoding="utf-8", xml_declaration=True)
        yield
    finally:
        for path, content in originals.items():
            path.write_bytes(content)


def shares_test_classes(directories: list[Path]) -> bool:
    """有模組使用其他模組的測試類別（test-jar）時，其他模組的測試也必須編譯。"""
    return any(
        re.search(
            r"<type>\s*test-jar|<classifier>\s*tests\b",
            (directory / "pom.xml").read_text("utf-8", "replace"),
        )
        for directory in directories
    )


@contextmanager
def isolated_build(
    repo: Path, module: PurePosixPath, candidate_class: str, java: JavaEnvironment
) -> Iterator[tuple[Path, list[str]]]:
    """提供建置目錄，以及選擇 pom 與模組的 Maven 參數。"""
    directory = (repo / module).resolve()
    root = build_root(repo, module)
    pom = target_pom(directory, candidate_class, java)
    if root == directory:
        with separate_pom(directory, pom) as path:
            yield root, ["-f", str(path)]
        return
    directories = reactor(root)
    poms = {directory / "pom.xml": pom}
    if not shares_test_classes(directories):
        for other in directories:
            if other != directory and (other / TEST_ROOT).is_dir():
                poms[other / "pom.xml"] = Pom(other / "pom.xml")
                poms[other / "pom.xml"].compile_no_tests()
    with replaced_poms(poms):
        yield root, [
            "-f",
            str(root / "pom.xml"),
            "-pl",
            directory.relative_to(root).as_posix(),
            "-am",
            # 相依的其他模組沒有候選測試，不算錯誤；兩個參數分別給 Surefire 2 與 3。
            "-DfailIfNoTests=false",
            "-Dsurefire.failIfNoSpecifiedTests=false",
        ]
