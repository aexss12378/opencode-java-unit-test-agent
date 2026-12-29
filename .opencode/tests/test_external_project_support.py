"""確認工具能直接用在沒有為它調整過設定的 Maven 專案。"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

from unit_test_fixtures import add_upstream, skip_probe
from java_environment import JavaEnvironment
from prepare_unit_test_workspaces import prepare
from java_environment import DEFAULT_JACOCO_VERSION, JACOCO_PLUGIN
from maven_isolation import separate_pom, target_pom
from validate_unit_test import run_maven

JAVA = JavaEnvironment(Path("/jdk"), 17, 17, {})
JACOCO_0_8_12 = JavaEnvironment(Path("/jdk"), 17, 17, {JACOCO_PLUGIN: "0.8.12"})
NAMESPACE = {"m": "http://maven.apache.org/POM/4.0.0"}


def plugin(group: str, artifact: str, extra: str = "") -> str:
    return (
        f"<plugin><groupId>{group}</groupId><artifactId>{artifact}</artifactId>{extra}</plugin>"
    )


def execution(*goals: str) -> str:
    listed = "".join(f"<goal>{goal}</goal>" for goal in goals)
    return f"<execution><goals>{listed}</goals></execution>"


class ValidationPomTest(unittest.TestCase):
    def generate(self, build: str, java: JavaEnvironment = JAVA) -> ET.Element:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "pom.xml"
            source.write_text(
                f'<project xmlns="{NAMESPACE["m"]}">{build}</project>', encoding="utf-8"
            )
            before = source.read_bytes()
            with separate_pom(root, target_pom(root, "example.FooTest", java)) as path:
                generated = ET.parse(path).getroot()
            self.assertEqual([item.name for item in root.iterdir()], ["pom.xml"])
            self.assertEqual(source.read_bytes(), before)
            return generated

    def find(self, root: ET.Element, artifact: str) -> ET.Element:
        found = [
            node
            for node in root.findall("m:build/m:plugins/m:plugin", NAMESPACE)
            if node.findtext("m:artifactId", namespaces=NAMESPACE) == artifact
        ]
        self.assertEqual(len(found), 1)
        return found[0]

    def goals(self, node: ET.Element) -> list[str | None]:
        return [goal.text for goal in node.iterfind(".//m:goal", NAMESPACE)]

    def test_adds_jacoco_when_missing(self) -> None:
        jacoco = self.find(self.generate(""), "jacoco-maven-plugin")
        self.assertEqual(self.goals(jacoco), ["prepare-agent"])
        self.assertEqual(
            jacoco.findtext("m:version", namespaces=NAMESPACE), DEFAULT_JACOCO_VERSION
        )

    def test_keeps_project_jacoco_settings(self) -> None:
        declared = plugin(
            "org.jacoco",
            "jacoco-maven-plugin",
            f"<version>0.8.12</version><executions>{execution('prepare-agent')}</executions>",
        )
        jacoco = self.find(
            self.generate(f"<build><plugins>{declared}</plugins></build>", JACOCO_0_8_12),
            "jacoco-maven-plugin",
        )
        self.assertEqual(self.goals(jacoco), ["prepare-agent"])
        self.assertEqual(jacoco.findtext("m:version", namespaces=NAMESPACE), "0.8.12")

    def test_uses_managed_jacoco_version(self) -> None:
        managed = plugin("org.jacoco", "jacoco-maven-plugin", "<version>0.8.12</version>")
        jacoco = self.find(
            self.generate(
                f"<build><pluginManagement><plugins>{managed}</plugins></pluginManagement></build>",
                JACOCO_0_8_12,
            ),
            "jacoco-maven-plugin",
        )
        self.assertEqual(jacoco.findtext("m:version", namespaces=NAMESPACE), "0.8.12")
        self.assertEqual(self.goals(jacoco), ["prepare-agent"])

    def test_skips_groovy_tests_but_keeps_groovy_main_code(self) -> None:
        groovy = plugin(
            "org.codehaus.gmavenplus",
            "gmavenplus-plugin",
            "<executions>"
            + execution("addTestSources", "compileTests")
            + execution("compile", "compileTests")
            + "</executions>",
        )
        generated = self.find(
            self.generate(f"<build><plugins>{groovy}</plugins></build>"), "gmavenplus-plugin"
        )
        self.assertEqual(self.goals(generated), ["compile"])
        self.assertEqual(len(generated.findall(".//m:execution", NAMESPACE)), 1)

    def test_maven_command_works_before_3_6_1_and_always_reports_coverage(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "pom.xml").write_text("<project/>", encoding="utf-8")
            with patch("validate_unit_test.run_command") as run:
                run.return_value = subprocess.CompletedProcess([], 0, "", "")
                run_maven(root, "example.FooTest", JAVA)
        command = run.call_args.args[0]
        self.assertNotIn("-ntp", command)
        self.assertEqual(command[-2:], ["test", f"org.jacoco:jacoco-maven-plugin:{DEFAULT_JACOCO_VERSION}:report"])


class PrepareWorktreeTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name).resolve()
        self.git("init", "-q")
        add_upstream(self.repo)
        # 這組測試只看工作樹。
        patcher = patch("prepare_unit_test_workspaces.resolve_java", return_value=JAVA)
        patcher.start()
        self.addCleanup(patcher.stop)

    def git(self, *arguments: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
             "-c", "commit.gpgsign=false", *arguments],
            cwd=self.repo, check=True, capture_output=True, text=True,
        ).stdout

    def commit(self, gitignore: str) -> None:
        (self.repo / ".gitignore").write_text(gitignore, encoding="utf-8")
        source = self.repo / "src/main/java/example/Foo.java"
        source.parent.mkdir(parents=True)
        source.write_text("package example;\nclass Foo {}\n", encoding="utf-8")
        (self.repo / "pom.xml").write_text("<project/>", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "init")
        skip_probe(self.repo)

    def test_excludes_worktrees_locally_without_touching_gitignore(self) -> None:
        self.commit("target/")
        exclude = self.repo / ".git/info/exclude"
        exclude.parent.mkdir(exist_ok=True)
        exclude.write_text("mine", encoding="utf-8")

        for _ in range(2):
            result = prepare(self.repo, ["example.Foo"])
            self.assertTrue((self.repo / result["worktrees"][0]["worktree"]).is_dir())

        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(exclude.read_text(encoding="utf-8"), "mine\n/unit-test-worktrees/\n")

    def test_existing_gitignore_rule_is_enough(self) -> None:
        self.commit("unit-test-worktrees/\n")
        before = (self.repo / ".git/info/exclude").read_bytes()
        prepare(self.repo, ["example.Foo"])
        self.assertEqual((self.repo / ".git/info/exclude").read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
