"""確認突變測試能處理靠 Lombok 產生程式碼的受測類別。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from test_validate_unit_test import junit_jars, write
from validate_unit_test import JAVA_TOOLS

# 使用 days() 而不是 getDays()，只有讀到 lombok.config 才能編譯。
LOMBOK_CONFIG = "lombok.accessors.fluent = true\n"
LOAN = """package example;

import lombok.Builder;
import lombok.NonNull;
import lombok.SneakyThrows;
import lombok.Value;

@Value
@Builder
public class Loan {
    @NonNull String id;
    int days;
    boolean open;

    public boolean late(int today) {
        return today > days() && open;
    }

    @SneakyThrows
    public int left(int today) {
        return days() - today;
    }

    public String label() {
        return id();
    }
}
"""
LOAN_TEST = """package example;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Test;

class LoanTest {
    private final Loan loan = Loan.builder().id("A").days(3).open(true).build();

    @Test
    void check() {
        CHECKS
    }
}
"""


def launcher_jar() -> Path:
    engine = next(jar for jar in junit_jars() if jar.name.startswith("junit-platform-engine-"))
    version = engine.parent.name
    return engine.parents[2] / f"junit-platform-launcher/{version}/junit-platform-launcher-{version}.jar"


def lombok_jar() -> Path | None:
    jars = sorted((Path.home() / ".m2/repository/org/projectlombok/lombok").glob("*/lombok-*.jar"))
    return next((jar for jar in reversed(jars) if jar.name == f"lombok-{jar.parent.name}.jar"), None)


@unittest.skipUnless(
    shutil.which("javac") and junit_jars() and lombok_jar(),
    "需要 JDK，以及本機 Maven 儲存庫的 JUnit 5 與 Lombok",
)
class LombokMutationTest(unittest.TestCase):
    def mutate(self, checks: str) -> dict[str, object]:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = Path("src/main/java/example/Loan.java")
            test = Path("src/test/java/example/LoanTest.java")
            write(root / "lombok.config", LOMBOK_CONFIG)
            write(root / source, LOAN)
            write(root / test, LOAN_TEST.replace("CHECKS", checks))
            for name in ("tool", "work"):
                (root / name).mkdir()
            lombok = str(lombok_jar())
            classpath = os.pathsep.join(
                [str(root / "classes"), *map(str, junit_jars()), str(launcher_jar()), lombok]
            )
            for command in (
                ["javac", "-cp", classpath, "-processorpath", lombok, "-d", "classes", str(source), str(test)],
                ["javac", "-encoding", "UTF-8", "-d", "tool", str(JAVA_TOOLS / "MutationTester.java")],
            ):
                subprocess.run(command, cwd=root, check=True, capture_output=True)
            result = subprocess.run(
                [
                    "java", "-cp", "tool", "MutationTester", str(source), "example.Loan", "example.LoanTest",
                    classpath, "work", "2", str(JAVA_TOOLS / "MutationTestRunner.java"),
                ],
                cwd=root, check=True, capture_output=True, text=True,
            )
            report = json.loads(result.stdout)
            self.assertNotIn("error", report)
            return report

    def test_reports_only_code_written_in_the_source_file(self) -> None:
        result = self.mutate("")
        self.assertEqual(
            {(item["line"], item["original"], item["mutated"]) for item in result["survivors"]},
            {
                (16, "today > days() && open", "!(today > days() && open)"),
                (16, "today > days()", "today >= days()"),
                (16, "today > days()", "true"),
                (16, "open", "true"),
                (21, "days() - today", "days() + today"),
                (21, "days() - today", "(int) ((days() - today) + 1)"),
                (25, "id()", '((id()) + "#")'),
            },
        )

    def test_strong_tests_detect_every_change(self) -> None:
        result = self.mutate(
            "assertEquals(true, loan.late(4)); assertEquals(false, loan.late(3));"
            ' assertEquals(false, Loan.builder().id("A").days(3).build().late(4));'
            ' assertEquals(2, loan.left(1)); assertEquals("A", loan.label());'
        )
        self.assertEqual(result["survivors"], [])
        # Lombok 產生的程式碼若被拿來改壞，會出現大量無法編譯的版本。
        self.assertEqual(result["not_compilable"], 0)
        self.assertEqual((result["killed"], result["total"]), (7, 7))


if __name__ == "__main__":
    unittest.main()
