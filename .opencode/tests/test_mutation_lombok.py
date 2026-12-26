"""確認突變測試能處理靠 Lombok 產生程式碼的受測類別。"""

from __future__ import annotations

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
from unit_test_mutation import MutationRun, run_mutation_tests
from validate_unit_test import JAVA_TOOLS, child_environment, run_command

# 使用 days() 而不是 getDays()，只有讀到 lombok.config 才能編譯。
# 關掉標記等同舊版 Lombok：PIT 認不出哪些是產生的程式碼。
LOMBOK_CONFIG = "lombok.accessors.fluent = true\nlombok.addLombokGeneratedAnnotation = false\n"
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
# 受測專案常間接帶入舊版 ASM，讀不懂新版 class 檔就會拋出這個例外。
OLD_ASM = """package org.objectweb.asm;

public class ClassReader {
    public ClassReader(byte[] bytes) {
        throw new IllegalArgumentException();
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
    def mutate(self, checks: str, old_asm: str = "") -> MutationRun:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = "src/main/java/example/Loan.java"
            test = "src/test/java/example/LoanTest.java"
            write(root / "lombok.config", LOMBOK_CONFIG)
            write(root / source, LOAN)
            write(root / test, LOAN_TEST.replace("CHECKS", checks))
            lombok = str(lombok_jar())
            classpath = os.pathsep.join(
                [str(root / "classes"), *map(str, junit_jars()), str(launcher_jar()), lombok]
            )
            others = []
            if old_asm:
                write(root / "asm/ClassReader.java", old_asm)
                others = ["asm/ClassReader.java"]
            subprocess.run(
                [
                    "javac", "-g", "-cp", classpath, "-processorpath", lombok, "-d", "classes",
                    source, test, *others,
                ],
                cwd=root, check=True, capture_output=True,
            )
            return run_mutation_tests(
                root, root, source, "example.Loan", "example.LoanTest",
                Path(shutil.which("javac") or "").resolve().parents[1],
                classpath, JAVA_TOOLS / "CandidateTestRunner.java", set(), run_command, child_environment(),
            )

    def test_reports_only_code_written_in_the_source_file(self) -> None:
        result = self.mutate("")
        self.assertEqual({item["line"] for item in result.survivors}, {16, 21, 25})
        self.assertIn(
            (21, "算術運算", "return days() - today;", "Replaced integer subtraction with addition"),
            [(x["line"], x["operator"], x["original"], x["mutated"]) for x in result.survivors],
        )

    def test_old_asm_of_the_project_does_not_break_mutation(self) -> None:
        expected = self.mutate("")
        result = self.mutate("", OLD_ASM)
        self.assertEqual(result.summary, expected.summary)
        self.assertEqual(result.survivors, expected.survivors)

    def test_strong_tests_detect_every_change(self) -> None:
        result = self.mutate(
            "assertEquals(true, loan.late(4)); assertEquals(false, loan.late(3));"
            ' assertEquals(false, Loan.builder().id("A").days(3).build().late(4));'
            ' assertEquals(2, loan.left(1)); assertEquals("A", loan.label());'
        )
        self.assertEqual(result.survivors, [])
        self.assertGreater(result.summary["total"], 10)


if __name__ == "__main__":
    unittest.main()
