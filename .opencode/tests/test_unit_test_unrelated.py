from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPOSITORY = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY / ".opencode/tools"))

import publish_unit_test
import unit_test_unrelated
from publish_unit_test import add_unrelated_tests, combine
from test_validate_unit_test import foo_target, junit_jars, write
from unit_test_marks import insert
from unit_test_pr_body import ClassReport, unrelated_lines
from unit_test_records import UnrelatedFieldTests
from unit_test_unrelated import generate, generated_names
from validate_unit_test import RequestError, maven_test_environment

GENERATED: UnrelatedFieldTests = {
    "helpers": "    private static void changes() {}\n",
    "tests": [
        {
            "method": "open",
            "fields": ["note"],
            "source": "    @Test\n    public void unrelatedFieldsDoNotAffectOpen() {\n    }\n",
        }
    ],
}
ORIGINAL = b"package example;\n\nclass Helper { }\n\nclass FooTest {\n    void works() { }\n}\n"

FOO = """package example;

import java.util.Date;

public class Foo extends Base {
    public enum Kind { PLAIN, RARE }

    private Kind kind;
    private Date returned;
    private Integer days;
    private String note;
    private String secret;

    public void setKind(Kind kind) { this.kind = kind; }
    public void setReturned(Date returned) { this.returned = returned; }
    public void setDays(Integer days) { this.days = days; }
    public void setNote(String note) { this.note = note; }
    public void setSecret(String secret) { this.secret = secret; }
    public void setBroken(int value) throws java.io.IOException { }

    public String getNote() { return note; }

    /** 和現在時間比較。 */
    public boolean isLate(Foo other) { return returned != null && returned.before(new Date()) && other.kind == Kind.RARE; }

    public double fee() { return days == null ? 0 : days * 1.5; }

    /** 數字和今天有關，明天就不同。 */
    public long age() { return returned == null ? -1 : System.currentTimeMillis() - returned.getTime(); }

    /** 位元組碼看不出讀了 secret。 */
    public boolean hidden() throws Exception {
        return Foo.class.getDeclaredField("sec" + "ret").get(this) != null;
    }

    public boolean unused() { return true; }

    public void close() { }
}
"""
BASE = """package example;

public class Base {
    private boolean voided;

    public void setVoided(boolean voided) { this.voided = voided; }
    public boolean isVoided() { return voided; }
}
"""


def report() -> ClassReport:
    return ClassReport(
        "example.Foo",
        {
            "outcome": "passed",
            "decisions": [],
            "rules": [],
            "assumptions": [],
            "untested": [],
            "test_sha256": "",
            "survivors": [],
            "commit_sha": "",
            "unrelated_fields": GENERATED,
        },
    )


class InsertTest(unittest.TestCase):
    def test_block_goes_into_the_test_class_and_is_replaced(self) -> None:
        for content in (ORIGINAL, ORIGINAL.replace(b"\n", b"\r\n")):
            for ascii_only in (False, True):
                with self.subTest(content=content, ascii_only=ascii_only):
                    once = insert(content, "FooTest", GENERATED, ascii_only=ascii_only)
                    self.assertTrue(once.startswith(content.rstrip(b"}\r\n")))
                    self.assertTrue(once.rstrip().endswith(b"}"))
                    self.assertEqual(once.count(b"\r\n") > 0, b"\r\n" in content)
                    self.assertEqual(once.isascii(), ascii_only)
                    self.assertEqual(generated_names(once.decode()), {"unrelatedFieldsDoNotAffectOpen"})
                    self.assertEqual(insert(once, "FooTest", GENERATED, ascii_only=ascii_only), once)
        self.assertEqual(generated_names(ORIGINAL.decode()), set())

    def test_problems_keep_the_original_file(self) -> None:
        item = report()
        self.assertEqual(add_unrelated_tests(item, b"class Other { }", ascii_only=False), b"class Other { }")
        self.assertIn("沒有加上", "".join(unrelated_lines([item])))
        with self.assertRaisesRegex(RequestError, "UTF-8"):
            insert(ORIGINAL, "FooTest", {**GENERATED, "helpers": "中文"}, ascii_only=True)

    def test_failing_generated_tests_do_not_exclude_the_class(self) -> None:
        item = report()
        picked: list[str | None] = []
        with (
            patch.object(publish_unit_test, "git"),
            patch.object(publish_unit_test, "find_module"),
            patch.object(publish_unit_test, "resolve_java"),
            patch.object(
                publish_unit_test, "pick_commit", side_effect=lambda _, each, *__: picked.append(each.unrelated_problem)
            ),
            patch.object(
                publish_unit_test, "run_group_tests", side_effect=[(0, {"example.Foo": "壞了"}), (3, {})]
            ),
        ):
            self.assertEqual(combine(Path("."), "base", [item]), 3)
        self.assertIsNone(item.excluded_reason)
        self.assertEqual(picked, [None, "加上後沒有通過：壞了"])


@unittest.skipUnless(shutil.which("javac") and junit_jars(), "需要 JDK 與本機 Maven 儲存庫的 JUnit 5")
class GenerateTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.target = foo_target(self.root)
        self.classes = self.root / "target/classes"
        self.classes.mkdir(parents=True)
        self.classpath = os.pathsep.join([str(self.classes), *map(str, junit_jars())])
        write(self.root / "src/main/java/example/Base.java", BASE)
        write(self.root / self.target.test_file, "package example;\nimport org.junit.jupiter.api.Test;\nclass FooTest { @Test void a() { } }\n")
        self.compile(FOO)
        java_home = Path(shutil.which("javac") or "").resolve().parents[1]
        write(
            self.root / "target/surefire-reports/TEST-example.FooTest.xml",
            f'<testsuite><properties><property name="java.home" value="{java_home}"/>'
            f'<property name="surefire.test.class.path" value="{self.classpath}"/></properties>'
            '<testcase classname="example.FooTest" name="a"/></testsuite>',
        )

    def compile(self, source: str) -> None:
        write(self.root / "src/main/java/example/Foo.java", source)
        files = [*self.root.glob("src/main/java/example/*.java"), self.root / self.target.test_file]
        subprocess.run(
            ["javac", "-nowarn", "-cp", self.classpath, "-d", str(self.classes), *map(str, files)],
            check=True, capture_output=True,
        )

    def covered(self, *methods: str) -> None:
        write(
            self.root / "target/site/jacoco/jacoco.xml",
            '<report><class name="example/Foo">'
            + "".join(
                f'<method name="{name}"><counter type="INSTRUCTION" missed="0" covered="{int(name != "unused")}"/></method>'
                for name in methods
            )
            + "</class></report>",
        )

    def passes(self) -> bool:
        _, classpath, source = maven_test_environment(self.root, "TEST-example.FooTest.xml")
        runner = self.root / "runner"
        runner.mkdir(exist_ok=True)
        subprocess.run(["javac", "-cp", classpath, "-d", str(runner), str(source)], check=True, capture_output=True)
        return subprocess.run(
            ["java", "-cp", f"{runner}{os.pathsep}{classpath}", "CandidateTestRunner", "example.FooTest"],
            check=False, capture_output=True,
        ).returncode == 0

    def test_generated_tests_catch_an_added_condition(self) -> None:
        self.covered("isLate", "fee", "age", "hidden", "unused", "getNote", "close")
        generated = generate(self.target)
        found: dict[str, list[list[str]]] = {}
        for test in generated["tests"]:
            found.setdefault(test["method"], []).append(test["fields"])
        everything = {"days", "kind", "note", "returned", "secret", "voided"}
        # unused 沒有被候選測試執行過；getNote 只回傳欄位；close 沒有結果。
        self.assertEqual(
            {name: [everything - set(fields) for fields in lists] for name, lists in found.items()},
            {
                "age": [{"returned"}],
                "fee": [{"days"}],
                "hidden": [{"secret"}],
                # 第一個是受測物件，第二個是參數；同一個類別的兩個物件分不出誰讀了哪個欄位。
                "isLate": [{"kind", "returned"}, {"kind", "returned"}],
            },
        )
        # 由日期算出的數字明天就不同，只留下沒有日期的情況。
        age = next(test["source"] for test in generated["tests"] if test["method"] == "age")
        self.assertNotIn("setReturned(new", age)
        self.assertEqual(generate(self.target), generated)

        file = self.root / self.target.test_file
        file.write_bytes(insert(file.read_bytes(), "FooTest", generated, ascii_only=True))
        self.compile(FOO)
        self.assertTrue(self.passes())
        for before, after in (
            ("return days == null", "return days == null || isVoided()"),
            ("other.kind == Kind.RARE", 'other.kind == Kind.RARE && !"abc".equals(other.note)'),
        ):
            with self.subTest(after=after):
                self.compile(FOO.replace(before, after))
                self.assertFalse(self.passes())

    def test_nothing_is_generated_without_a_no_argument_constructor(self) -> None:
        self.covered("fee")
        self.compile(FOO.replace("    private Kind kind;", "    Foo(int days) { }\n    private Kind kind;"))
        self.assertEqual(generate(self.target), {"helpers": "", "tests": []})

    def test_failure_has_a_reason(self) -> None:
        self.covered("fee")
        with patch.object(unit_test_unrelated, "maven_test_environment", return_value=(Path("/none"), "", Path("x"))):
            with self.assertRaises((RequestError, OSError)):
                generate(self.target)


if __name__ == "__main__":
    unittest.main()
