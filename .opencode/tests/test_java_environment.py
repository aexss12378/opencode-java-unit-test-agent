"""確認 Java 版本判斷、JDK 選用，並以各 LTS 版本的最小 Maven 專案實跑驗證流程。"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPOSITORY = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY / ".opencode/tools"))

import java_environment
from unit_test_fixtures import add_upstream
from java_environment import (
    JACOCO_PLUGIN,
    SUREFIRE_PLUGIN,
    BuildSettings,
    JavaEnvironment,
    JavaEnvironmentError,
    inspect_project,
    jacoco_minimum,
    read_build_settings,
    read_effective_pom,
    resolve_java,
)
from check_unit_test_pull_request import check_pull_request
from prepare_unit_test_workspaces import prepare
from unit_test_suspicions import analyze
from unit_test_unrelated import block_text, generate
from validate_unit_test import (
    child_environment,
    load_target,
    maven_test_environment,
    run_command,
    target_source,
    validate,
)


def write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


class EffectivePomTest(unittest.TestCase):
    def read(self, properties: str = "", configuration: str = "", plugins: str = ""):
        with tempfile.TemporaryDirectory() as temporary:
            pom = Path(temporary) / "pom.xml"
            write(
                pom,
                '<project xmlns="http://maven.apache.org/POM/4.0.0">'
                f"<properties>{properties}</properties><build><plugins><plugin>"
                "<artifactId>maven-compiler-plugin</artifactId>"
                f"<configuration>{configuration}</configuration></plugin>{plugins}"
                "</plugins></build></project>",
            )
            return read_effective_pom(pom)

    def test_declared_versions(self) -> None:
        release = "<maven.compiler.release>17</maven.compiler.release>"
        target = "<maven.compiler.target>1.8</maven.compiler.target>"
        for expected, properties, configuration in (
            (None, "", ""),
            (17, release, ""),
            (8, target, ""),
            (17, release + target, ""),
            (11, release, "<release>11</release>"),
            (21, release, "<testRelease>21</testRelease>"),
            (8, "", "<source>1.7</source><target>1.7</target>"),
        ):
            with self.subTest(properties=properties, configuration=configuration):
                self.assertEqual(self.read(properties, configuration), (expected, {}))

    def test_jacoco_version(self) -> None:
        plugin = "<plugin><artifactId>jacoco-maven-plugin</artifactId><version>0.8.3</version></plugin>"
        self.assertEqual(self.read(plugins=plugin), (None, {JACOCO_PLUGIN: "0.8.3"}))

    def test_project_without_plugins(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            pom = Path(temporary) / "pom.xml"
            write(pom, "<project/>")
            self.assertEqual(read_effective_pom(pom), (None, {}))


class BuildSettingsTest(unittest.TestCase):
    def surefire(self, surefire: str = "", jacoco: str = "") -> dict[str, str]:
        with tempfile.TemporaryDirectory() as temporary:
            pom = Path(temporary) / "pom.xml"
            write(
                pom,
                "<project><build><plugins>"
                f"<plugin><artifactId>maven-surefire-plugin</artifactId>{surefire}</plugin>"
                f"<plugin><artifactId>jacoco-maven-plugin</artifactId>{jacoco}</plugin>"
                "</plugins></build></project>",
            )
            settings = read_build_settings(pom).surefire
        self.assertEqual({key: settings.pop(key) for key in ALWAYS}, ALWAYS)
        return settings

    def test_coverage_agent_survives_a_fixed_arg_line(self) -> None:
        def configuration(value: str) -> str:
            return f"<configuration><argLine>{value}</argLine></configuration>"

        for value in ("@{argLine} -Xmx1g", "${argLine} -Xmx1g"):
            self.assertEqual(self.surefire(configuration(value)), {})
        self.assertEqual(
            self.surefire(configuration("-Xmx1g")), {"argLine": "@{argLine} -Xmx1g"}
        )
        custom = "<configuration><propertyName>agent</propertyName></configuration>"
        self.assertEqual(self.surefire(configuration("${agent} -Xmx1g"), custom), {})
        self.assertEqual(
            self.surefire(configuration("-Xmx1g"), custom), {"argLine": "@{agent} -Xmx1g"}
        )

    def test_execution_settings_win(self) -> None:
        self.assertEqual(
            self.surefire(
                "<configuration><forkCount>1</forkCount></configuration><executions><execution>"
                "<id>default-test</id><configuration><forkCount>0</forkCount></configuration>"
                "</execution></executions>"
            ),
            {"forkCount": "1"},
        )

    def test_source_encoding(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            pom = Path(temporary) / "pom.xml"
            write(pom, "<project/>")
            self.assertEqual(read_build_settings(pom).source_encoding, "UTF-8")
            write(
                pom,
                "<project><properties><project.build.sourceEncoding>MS950"
                "</project.build.sourceEncoding></properties></project>",
            )
            self.assertEqual(read_build_settings(pom).source_encoding, "MS950")


class JacocoVersionTest(unittest.TestCase):
    def test_minimum_never_understates_versions_between_lts(self) -> None:
        self.assertIsNone(jacoco_minimum(8))
        self.assertEqual(jacoco_minimum(17), "0.8.8")
        self.assertEqual(jacoco_minimum(22), "0.8.14")
        self.assertEqual(jacoco_minimum(99), "0.8.15")

    def test_upgrades_only_when_too_old(self) -> None:
        def upgrade(java: int, jacoco: str | None) -> str | None:
            versions = {JACOCO_PLUGIN: jacoco} if jacoco else {}
            environment = JavaEnvironment(Path("/jdk"), java, java, versions)
            return environment.plugin_upgrades.get(JACOCO_PLUGIN)

        self.assertEqual(upgrade(25, "0.8.9"), "0.8.14")
        self.assertIsNone(upgrade(25, "0.8.15"))
        self.assertIsNone(upgrade(8, "0.7.9"))
        self.assertIsNone(upgrade(25, None))

    def test_old_surefire_is_upgraded(self) -> None:
        def upgrades(surefire: str) -> dict[tuple[str, str], str]:
            return JavaEnvironment(Path("/jdk"), 8, 8, {SUREFIRE_PLUGIN: surefire}).plugin_upgrades

        self.assertEqual(upgrades("2.12.4"), {SUREFIRE_PLUGIN: "2.22.2"})
        self.assertEqual(upgrades("2.22.2"), {})
        self.assertEqual(upgrades("3.0.0-M5"), {})


class ResolveJavaTest(unittest.TestCase):
    def resolve(self, required: int | None, versions: list[int], configured: int | None = None):
        def jdk(version: int) -> tuple[int, Path]:
            return version, Path(f"/jdk-{version}")

        with (
            patch.object(java_environment, "installed_jdks", lambda: iter(map(jdk, versions))),
            patch.object(
                java_environment,
                "configured_java_home",
                return_value=jdk(configured) if configured else None,
            ),
            patch.object(java_environment, "inspect_project", return_value=(required, {}, BuildSettings())),
        ):
            return resolve_java(Path("/project"), run_command)

    def test_uses_the_same_version(self) -> None:
        self.assertEqual(self.resolve(17, [21, 8, 17]).home, Path("/jdk-17"))
        self.assertEqual(self.resolve(21, [21, 8, 17]).home, Path("/jdk-21"))

    def test_undeclared_version_keeps_the_current_jdk(self) -> None:
        self.assertEqual(self.resolve(None, [21, 8]).version, 21)

    def test_configured_jdk_wins(self) -> None:
        result = self.resolve(8, [21, 8], configured=17)
        self.assertEqual(result.version, 17)
        self.assertEqual(result.summary()["note"], "專案宣告 Java 8，實際用 JDK 17 執行。")
        self.assertNotIn("note", self.resolve(17, [17]).summary())

    def test_missing_version_is_an_error(self) -> None:
        for required, installed, available in (
            (11, [21, 17], "17、21"),
            (11, [8, 25, 17], "8、17、25"),
            (21, [17, 8], "8、17"),
        ):
            with self.subTest(required=required, installed=installed), self.assertRaisesRegex(
                JavaEnvironmentError, f"需要 JDK {required}，但本機只找到 JDK {available}。"
            ):
                self.resolve(required, installed)

    def test_no_jdk_is_an_error(self) -> None:
        with self.assertRaisesRegex(JavaEnvironmentError, "找不到任何 JDK"):
            self.resolve(11, [])


ALWAYS = {"skip": "false", "skipTests": "false", "testFailureIgnore": "false"}


class InspectProjectTest(unittest.TestCase):
    def inspect_with(self, *outcomes: tuple[int, str]) -> tuple[object, int]:
        remaining = list(outcomes)

        def run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
            code, error = remaining.pop(0)
            if code == 0:
                output = next(x for x in command if x.startswith("-Doutput="))
                write(Path(output.removeprefix("-Doutput=")), "<project/>")
            return subprocess.CompletedProcess(command, code, "", error)

        with patch("java_environment.time.sleep"):
            return inspect_project(Path("/project"), Path("/jdk"), run), len(remaining)

    def test_download_failure_is_retried(self) -> None:
        for message in (
            "wget: Failed to fetch https://x",
            "[FATAL] Non-parseable POM /home/me/.m2/repository/org/x/1/x-1.pom: only whitespace",
        ):
            with self.subTest(message=message):
                result, remaining = self.inspect_with((1, message), (0, ""))
                self.assertEqual((result, remaining), ((None, {}, BuildSettings(surefire=ALWAYS)), 0))

    def test_other_failures_are_not_retried(self) -> None:
        with self.assertRaisesRegex(JavaEnvironmentError, "Non-parseable POM"):
            self.inspect_with((1, "[ERROR] Non-parseable POM"))


# 每個版本使用該版才有的語法，選錯較舊的 JDK 就無法編譯。
EXPRESSIONS = {
    8: "java.util.function.IntSupplier fee = () -> base + 5; return fee.getAsInt();",
    11: "var fee = base + 5; return fee;",
    17: "record Sum(int value) {} return new Sum(base + 5).value();",
    21: "Object fee = base + 5; return switch (fee) { case Integer value when value >= 0 -> value; default -> -1; };",
    25: "class Sum { final int value; Sum(int raw) { int sum = raw + 5; super(); value = sum; } } return new Sum(base).value;",
}
# 11、25 刻意使用無法分析該版 JDK 的 JaCoCo。
JACOCO = {8: "0.8.2", 11: "0.8.2", 17: "0.8.8", 21: "0.8.11", 25: "0.8.11"}
JUNIT = {8: "5.12.2", 11: "5.12.2", 17: "5.12.2", 21: "5.12.2", 25: "6.0.1"}


JUNIT_5_DEPENDENCY = "<groupId>org.junit.jupiter</groupId><artifactId>junit-jupiter</artifactId>"
JUNIT_4_DEPENDENCY = "<groupId>junit</groupId><artifactId>junit</artifactId>"


# Java 8 加 JUnit 4 的老專案通常也使用較舊的 Maven；工具用到新版才有的參數或外掛時會在這裡失敗。
OLD_MAVEN = "3.6.0"


def create_project(root: Path, version: int, junit4: bool = False) -> None:
    dependency = JUNIT_4_DEPENDENCY if junit4 else JUNIT_5_DEPENDENCY
    junit = "4.12" if junit4 else JUNIT[version]
    surefire = "2.20" if junit4 else "3.5.3"
    old_maven = junit4 and version == 8
    compiler = "3.8.1" if old_maven else "3.13.0"
    shutil.copy2(REPOSITORY / "mvnw", root / "mvnw")
    shutil.copytree(REPOSITORY / ".mvn", root / ".mvn")
    if old_maven:
        wrapper = root / ".mvn/wrapper/maven-wrapper.properties"
        content, replaced = re.subn(
            r"apache-maven(/|-)\d[\d.]*\d", rf"apache-maven\g<1>{OLD_MAVEN}", wrapper.read_text("utf-8")
        )
        assert replaced == 2, content
        wrapper.write_text(content, encoding="utf-8")
    write(root / ".gitignore", "target/\nunit-test-worktrees/\n")
    declared = (
        "<maven.compiler.source>1.8</maven.compiler.source><maven.compiler.target>1.8</maven.compiler.target>"
        if version == 8
        else f"<maven.compiler.release>{version}</maven.compiler.release>"
    )
    write(
        root / "pom.xml",
        f"""<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>example</groupId><artifactId>java-{version}</artifactId><version>1</version>
  <properties>{declared}<project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties>
  <dependencies><dependency>
    {dependency}<version>{junit}</version><scope>test</scope>
  </dependency></dependencies>
  <build><plugins>
    <plugin><artifactId>maven-compiler-plugin</artifactId><version>{compiler}</version></plugin>
    <plugin><artifactId>maven-surefire-plugin</artifactId><version>{surefire}</version></plugin>
    <plugin>
      <groupId>org.jacoco</groupId><artifactId>jacoco-maven-plugin</artifactId>
      <version>{JACOCO[version]}</version>
      <executions>
        <execution><goals><goal>prepare-agent</goal></goals></execution>
        <execution><id>report</id><phase>test</phase><goals><goal>report</goal></goals></execution>
      </executions>
    </plugin>
  </plugins></build>
</project>
""",
    )
    write(
        root / "src/main/java/example/Fee.java",
        "package example;\n\npublic class Fee extends Noted {\n    public int total(int base) {\n"
        f"        {EXPRESSIONS[version]}\n    }}\n}}\n",
    )
    write(
        root / "src/main/java/example/Noted.java",
        "package example;\n\nclass Noted {\n    String note;\n    void setNote(String value) { note = value; }\n}\n",
    )
    # 專案裡其他編譯不過的測試不能影響候選測試。
    write(root / "src/test/java/example/BrokenTest.java", "class BrokenTest { Missing missing; }\n")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgSign=false"]
    for arguments in (["init", "--quiet"], ["add", "--all"], ["commit", "--quiet", "-m", "base"]):
        subprocess.run([*git, *arguments], cwd=root, check=True)
    add_upstream(root)


JUNIT_5_TEST = """package example;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Test;

class FeeTest {
    @Test // UT-001
    void addsFee() { ASSERTIONS }
}
"""
JUNIT_4_TEST = """package example;

import static org.junit.Assert.assertEquals;

import org.junit.Test;

public class FeeTest {
    @Test // UT-001
    public void addsFee() { ASSERTIONS }
}
"""
STRONG = "assertEquals(15, new Fee().total(10)); assertEquals(5, new Fee().total(0)); assertEquals(0, new Fee().total(-5));"
# Java 21 的範例用 switch 的 default 處理負數。
JAVA_21_DEFAULT = " assertEquals(-1, new Fee().total(-7));"
WEAK = "assertEquals(true, new Fee().total(10) > 0);"


@unittest.skipUnless(
    os.environ.get("JAVA_VERSIONS_TEST"),
    "需要網路與各版 JDK；設定 JAVA_VERSIONS_TEST=1 執行",
)
class LtsProjectsTest(unittest.TestCase):
    """各版本互相獨立，可用 -k <測試名稱> 分開平行執行。"""

    def setUp(self) -> None:
        # 第一次執行要下載很多套件，容易被 Maven Central 限流。只有下載問題會重試，其他失敗不受影響。
        for module in ("java_environment", "validate_unit_test"):
            patcher = patch(f"{module}.ENVIRONMENT_RETRY_DELAYS", (5, 20, 60, 120, 240))
            patcher.start()
            self.addCleanup(patcher.stop)

    def check(self, version: int, junit4: bool = False) -> None:
        test_source = JUNIT_4_TEST if junit4 else JUNIT_5_TEST
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            create_project(root, version, junit4)
            prepared = prepare(root, ["example.Fee"])
            self.assertEqual(prepared["java"][0]["jdk_version"], version)
            data = {
                **prepared["worktrees"][0],
                "test_cases": [{"id": "UT-001", "scenario": "s", "expected": "e", "evidence": "x"}],
            }
            target = load_target(root, data)
            test_file = target.worktree / target.test_file

            strong = STRONG + (JAVA_21_DEFAULT if version == 21 else "")
            write(test_file, test_source.replace("ASSERTIONS", strong))
            result = validate(target, data)
            self.assertEqual(result["status"], "validation-passed", result)
            self.assertGreater(result["validation"]["mutation"]["total"], 0)
            upgraded = {
                item["plugin"] for item in result["validation"]["java"].get("plugin_upgrades", [])
            }
            self.assertEqual("jacoco-maven-plugin" in upgraded, version in (11, 25))
            self.assertEqual("maven-surefire-plugin" in upgraded, junit4)
            # SpotBugs 依 JDK 選不同版本。
            reports = result["validation"]["candidate_tests"]["reports"]
            java_home, classpath, _ = maven_test_environment(target.project, reports[0])
            analysis = analyze(
                target.project, target_source(target), target.target_class,
                java_home, classpath, run_command, child_environment(),
            )
            self.assertEqual(analysis, {"findings": [], "problem": None})

            generated = generate(target)
            self.assertEqual([test["fields"] for test in generated["tests"]], [["note"]])

            write(test_file, test_source.replace("ASSERTIONS", WEAK))
            self.assertEqual(validate(target, data)["status"], "mutation-survived")

            # 產生的測試已用專案的 JDK 與 JUnit 執行過；這裡再確認加進測試檔後不違反測試規範。
            write(test_file, test_source.replace("ASSERTIONS", "Thread.sleep(1); " + STRONG))
            content = test_file.read_text("utf-8").rstrip().removesuffix("}")
            write(test_file, content + block_text(generated, ascii_only=False) + "}\n")
            result = validate(target, data)
            self.assertEqual(result["status"], "lint-failed", result)
            self.assertEqual([item["rule"] for item in result["lint_violations"]], ["ThreadSleep"])

    def test_pull_request_check(self) -> None:
        """CI 不看本機驗證紀錄，直接從 PR 的提交重新驗證。"""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            create_project(root, 17)
            git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgSign=false"]
            subprocess.run([*git, "branch", "base"], cwd=root, check=True)
            for assertions, expected in ((STRONG, True), (WEAK, False)):
                write(
                    root / "src/test/java/example/FeeTest.java",
                    JUNIT_5_TEST.replace("ASSERTIONS", assertions),
                )
                for arguments in (["add", "--all"], ["commit", "--quiet", "-m", "test"]):
                    subprocess.run([*git, *arguments], cwd=root, check=True)
                self.assertEqual(check_pull_request(root, "base"), expected)

    def test_java_8(self) -> None:
        self.check(8)

    def test_java_11(self) -> None:
        self.check(11)

    def test_junit4_java_8(self) -> None:
        self.check(8, junit4=True)

    def test_junit4_java_11(self) -> None:
        self.check(11, junit4=True)

    def test_java_17(self) -> None:
        self.check(17)

    def test_java_21(self) -> None:
        self.check(21)

    def test_java_25(self) -> None:
        self.check(25)


if __name__ == "__main__":
    unittest.main()
