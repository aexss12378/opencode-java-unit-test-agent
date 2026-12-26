"""固定規則的測試。需要 JDK，並由 Maven 下載 PMD。

每個壞例子在該行行尾以 `// 違規 <規則>` 標示；沒有標示的行都不能被回報，用來控制誤判。
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPOSITORY = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY / ".opencode/tools"))

import unit_test_lint
from java_environment import JavaEnvironment, installed_jdks
from unit_test_lint import LintEnvironmentError, LintError, LintResult, lint_test, pmd_classpath
from validate_unit_test import Target, run_command, validate

MARK = re.compile(r"// 違規 (\w+)")

JUNIT_5 = """package example;

import static org.assertj.core.api.Assertions.*;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

import java.io.FileReader;
import java.math.BigDecimal;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.*;
import java.util.*;
import java.util.concurrent.ThreadLocalRandom;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.*;
import org.junit.jupiter.api.io.TempDir;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.Spy;

@SpringBootTest // 違規 SpringContext
@ExtendWith(SpringExtension.class) // 違規 SpringContext
@TestMethodOrder(MethodOrderer.OrderAnnotation.class) // 違規 TestOrder
class FooTest {
    private static final Clock CLOCK = Clock.fixed(Instant.parse("2026-01-01T00:00:00Z"), ZoneOffset.UTC);
    @Mock Repository repository;
    @Mock Foo mockedTarget; // 違規 MockedTarget
    @Spy
    Foo spiedTarget; // 違規 MockedTarget
    @Mock List<String> names; // 違規 MockedValue
    @InjectMocks Foo injected; // 違規 InjectMocks
    @TempDir Path folder; // 違規 ExternalResource

    @Test
    void time() throws Exception { // 違規 MissingAssertion
        Thread.sleep(10); // 違規 ThreadSleep
        TimeUnit.SECONDS.sleep(1); // 違規 ThreadSleep
        LocalDate.now(); // 違規 CurrentTime
        Instant.now(); // 違規 CurrentTime
        ZonedDateTime.now(ZoneId.of("Asia/Taipei")); // 違規 CurrentTime
        LocalDate.now(ZoneOffset.UTC); // 違規 CurrentTime
        System.currentTimeMillis(); // 違規 CurrentTime
        Clock.systemUTC(); // 違規 CurrentTime
        new Date(); // 違規 CurrentTime
        Calendar.getInstance(); // 違規 CurrentTime
        LocalDate.now(CLOCK);
        Instant.now(CLOCK);
        LocalDate.of(2026, 1, 1);
        new Date(0L);
        clock.now();
        scheduler.sleep(10);
    }

    @Test
    void random() { // 違規 MissingAssertion
        new Random().nextInt(); // 違規 RandomValue
        Math.random(); // 違規 RandomValue
        UUID.randomUUID(); // 違規 RandomValue
        ThreadLocalRandom.current().nextInt(); // 違規 RandomValue
        new Random(42).nextInt();
        UUID.fromString("00000000-0000-0000-0000-000000000001");
        Math.max(1, 2);
    }

    @Test
    void external() throws Exception { // 違規 MissingAssertion
        Files.readAllLines(Path.of("a")); // 違規 ExternalResource
        new FileReader("a"); // 違規 ExternalResource
        new ProcessBuilder("ls").start(); // 違規 ExternalResource
        new java.net.URL("http://localhost").openStream(); // 違規 ExternalResource
        Runtime.getRuntime().exec("ls"); // 違規 ExternalResource
        java.net.URI.create("http://localhost");
        Path.of("a").getFileName();
    }

    @Test
    void swallowed() {
        try {
            foo.run();
        } catch (IllegalStateException e) { // 違規 SwallowedException
        }
        try {
            foo.run();
        } catch (IllegalStateException e) { // 違規 SwallowedException
            assertEquals("x", e.getMessage());
        }
        try {
            foo.run();
            fail("應該丟出例外");
        } catch (IllegalStateException e) {
            assertEquals("x", e.getMessage());
        }
        Exception thrown = null;
        try {
            foo.run();
        } catch (IllegalStateException e) {
            thrown = e;
        }
        try {
            foo.run();
        } catch (IllegalStateException e) {
            throw new AssertionError(e);
        }
        try {
            assertEquals(1, foo.run());
        } catch (AssertionError e) { // 違規 SwallowedAssertion
        }
        try {
            assertEquals(1, foo.run());
        } catch (Throwable e) {
            throw e;
        }
    }

    @Test
    void conditional() {
        if (foo.ready()) { // 違規 ConditionalAssertion
            assertEquals(1, foo.run());
        }
        if (foo.run() == null) return; // 違規 ConditionalAssertion
        foo.find().ifPresent(value -> assertEquals(1, value)); // 違規 ConditionalAssertion
        for (State state : State.values()) {
            if (legal.contains(state)) {
                continue;
            }
            assertThrows(IllegalStateException.class, () -> foo.move(state));
        }
        for (State state : State.values()) {
            if (!legal.contains(state)) assertThrows(IllegalStateException.class, () -> foo.move(state));
        }
        if (foo.ready()) {
            assertEquals(1, foo.run());
        } else {
            assertEquals(2, foo.run());
        }
        if (foo.broken()) {
            fail("不應該發生");
        }
    }

    @Test
    void broad() {
        assertThrows(Exception.class, () -> foo.run()); // 違規 BroadException
        assertThatThrownBy(() -> foo.run()); // 違規 BroadException
        assertThatThrownBy(() -> foo.run()).isInstanceOf(RuntimeException.class); // 違規 BroadException
        assertThatExceptionOfType(Exception.class).isThrownBy(() -> foo.run()); // 違規 BroadException
        assertThatException().isThrownBy(() -> foo.run()); // 違規 BroadException
        assertAll(() -> assertThrows(RuntimeException.class, () -> foo.run())); // 違規 BroadException
        assertThrows(IllegalStateException.class, () -> foo.run());
        assertThatThrownBy(() -> foo.run()).isInstanceOf(IllegalStateException.class);
        assertThatThrownBy(() -> foo.run()).isInstanceOf(RuntimeException.class).hasMessage("壞了");
        assertThatThrownBy(() -> foo.run()).hasMessage("壞了").isInstanceOf(RuntimeException.class);
        assertThatExceptionOfType(RuntimeException.class).isThrownBy(() -> foo.run()).withMessage("壞了");
        RuntimeException error = assertThrows(RuntimeException.class, () -> foo.run());
        assertThat(foo.lastError()).isInstanceOf(RuntimeException.class);
    }

    @Test
    void interactions() {
        verify(repository, never()).save("a"); // 違規 NeverWithConcreteArguments
        verify(repository, times(0)).save(order, 1); // 違規 NeverWithConcreteArguments
        then(repository).should(never()).save("a"); // 違規 NeverWithConcreteArguments
        verify(repository, never()).save(any());
        verify(repository, never()).save(anyString(), eq(1));
        verify(repository, never()).save(eq("a"));
        verify(repository, never()).flush();
        verify(repository).save("a");
        verify(repository, times(1)).save("a");
        when(repository.find("a")).thenReturn("b");
        verify(repository).find("a"); // 違規 VerifiedQuery
    }

    @Test
    void mocks() { // 違規 MissingAssertion
        mock(Foo.class); // 違規 MockedTarget
        spy(new Foo()); // 違規 MockedTarget
        mock(BigDecimal.class); // 違規 MockedValue
        mock(Map.class); // 違規 MockedValue
        mock(Foo.class, CALLS_REAL_METHODS);
        mock(Repository.class);
        new Foo(mock(Repository.class));
    }

    @ParameterizedTest
    @EnumSource(State.class)
    void parameterized(State state) {
        if (legal.contains(state)) {
            return;
        }
        assertThrows(IllegalStateException.class, () -> foo.move(state));
    }

    private Integer helper() {
        if (foo.ready()) {
            return 1;
        }
        return null;
    }

    private void stop() {
        if (foo.ready()) {
            return;
        }
        foo.run();
    }
}
"""

ASSERTIONS = """package example;

class FooTest {
    @Test void exact() { assertThat(foo.x()).isEqualTo(1); }
    @Test void interaction() { verify(port, never()).go(any()); }
    @Test void exception() { assertThatThrownBy(() -> foo.x()).isInstanceOf(X.class); }
    @Test void noThrow() { assertThatCode(() -> foo.x()).doesNotThrowAnyException(); }
    @Test void grouped() { assertAll(() -> assertThat(foo.x()).isEqualTo(1)); }
    @Test void negative() { assertEquals(-1, foo.x()); }
    @Test void sameCallTwice() { assertEquals(foo.x(), foo.x()); }
    @Test void notNullAndMore() { assertThat(foo.x()).isNotNull().isEqualTo(1); }
    @Test void viaHelper() { check(1); }
    @Test void viaThis() { this.check(1); }
    @Test void viaSeveralHelpers() { first(); }
    private void first() { second(); }
    private void second() { third(); }
    private void third() { check(3); }
    private void check(int value) { assertEquals(value, foo.x()); }
    void notATest() { }

    @Test void none() { foo.x(); when(port.y()).thenReturn(1); } // 違規 MissingAssertion
    @Test void sameNameElsewhere() { foo.check(1); } // 違規 MissingAssertion
    @Test void emptyHelper() { nothing(); } // 違規 MissingAssertion
    private void nothing() { again(); }
    private void again() { nothing(); }
    @Test void dangling() { assertThat(foo.x()); } // 違規 MissingAssertion
    @Test void constant() { assertThat(true).isTrue(); assertEquals(1, 1); assertTrue(true); } // 違規 MissingAssertion
    @Test void sameVariable() { int r = foo.x(); assertThat(r).as("r").isEqualTo(r); assertEquals(r, r); } // 違規 MissingAssertion
    @ParameterizedTest void notNull() { assertThat(foo.x()).isNotNull(); assertNotNull(foo.x()); } // 違規 MissingAssertion
}
"""

JUNIT_4 = """package example;

import static org.junit.Assert.*;

import org.junit.*;
import org.junit.rules.TemporaryFolder;
import org.junit.runner.RunWith;
import org.junit.runners.MethodSorters;
import org.mockito.junit.MockitoJUnitRunner;

@RunWith(MockitoJUnitRunner.class)
@FixMethodOrder(MethodSorters.NAME_ASCENDING) // 違規 TestOrder
public class FooTest {
    @Rule public TemporaryFolder folder = new TemporaryFolder(); // 違規 ExternalResource

    @Test(expected = Exception.class) // 違規 BroadException
    public void broad() {
        new Foo().run();
    }

    @Test(expected = IllegalStateException.class)
    public void specific() {
        new Foo().run();
    }

    @RunWith(SpringRunner.class) // 違規 SpringContext
    public static class Other {
    }
}
"""


def jdk() -> tuple[int, Path]:
    return next(installed_jdks())


class LintTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # PMD 的位置只需要向 Maven 查一次。
        cls.version, cls.java_home = jdk()
        with tempfile.TemporaryDirectory() as temporary:
            classpath = pmd_classpath(
                REPOSITORY, Path(temporary), cls.java_home, run_command, dict(os.environ)
            )
        patcher = patch.object(unit_test_lint, "pmd_classpath", return_value=classpath)
        patcher.start()
        cls.addClassCleanup(patcher.stop)

    def lint(self, test: str, target: str = "class Foo {}") -> LintResult:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "FooTest.java").write_text(test, encoding="utf-8")
            (root / "Foo.java").write_text(target, encoding="utf-8")
            return lint_test(
                root, "FooTest.java", "Foo.java", self.java_home, self.version, run_command,
                dict(os.environ),
            )

    def rules(self, body: str, target: str = "class Foo {}") -> set[str]:
        source = f"import java.time.*;\nimport java.util.*;\nclass FooTest {{\n{body}\n}}\n"
        return {item["rule"] for item in self.lint(source, target).violations}


class RulesTest(LintTestCase):
    def check(self, source: str) -> set[str]:
        expected = {
            (rule, number)
            for number, line in enumerate(source.splitlines(), start=1)
            for rule in MARK.findall(line)
        }
        actual = {
            (item["rule"], line)
            for item in self.lint(source).violations
            for line in item["lines"]
        }
        self.assertEqual(actual - expected, set(), "誤判")
        self.assertEqual(expected - actual, set(), "漏抓")
        return {rule for rule, _ in expected}

    def test_bad_lines_are_reported_and_good_lines_are_not(self) -> None:
        covered = self.check(JUNIT_5) | self.check(JUNIT_4) | self.check(ASSERTIONS)
        ruleset = (unit_test_lint.LINT_DIRECTORY / "ruleset.xml").read_text(encoding="utf-8")
        defined = set(re.findall(r'<rule name="(\w+)"', ruleset))
        self.assertEqual(defined - unit_test_lint.TARGET_RULES, covered)
        self.assertLessEqual(set(unit_test_lint.EXEMPTIONS), defined)
        self.assertLessEqual(set(unit_test_lint.EXEMPTIONS.values()), defined)

    def test_only_redundant_query_verification_is_reported(self) -> None:
        stub = 'when(port.findBy("a")).thenReturn("b"); '
        bad = (
            stub + 'verify(port).findBy("a");',
            stub + 'verify(this.port).findBy("a");',
            stub + 'verify(port, atLeastOnce()).findBy("a");',
            'given(port.findBy("a")).willReturn("b"); then(port).should().findBy("a");',
            'doReturn("b").when(port).findBy("a"); verify(port).findBy("a");',
        )
        good = (
            # 次數本身是規則，或規格要求不得呼叫。
            stub + 'verify(port, times(1)).findBy("a");',
            stub + "verify(port, never()).findBy(any());",
            # 會改變狀態的動作，即使有回傳值。
            'when(port.save("a")).thenReturn("a"); verify(port).save("a");',
            "when(port.getAndIncrement()).thenReturn(1); verify(port).getAndIncrement();",
            'when(port.findForUpdate("a")).thenReturn("b"); verify(port).findForUpdate("a");',
            # 回傳預設值，從結果看不出有沒有查詢。
            'when(port.exists("a")).thenReturn(false); verify(port).exists("a");',
            'when(port.findBy("a")).thenReturn(Optional.empty()); verify(port).findBy("a");',
            # 沒有設定回傳值，或設定的是另一個替身。
            'verify(port).findBy("a");',
            stub + 'verify(other).findBy("a");',
        )
        # 每個例子用不同名稱的替身，放在同一支檔案也不會互相影響。
        lines = [
            f"@Test void x{i}() {{ {body.replace('port', f'port{i}')} }}{mark}"
            for i, (body, mark) in enumerate(
                [(body, " // 違規 VerifiedQuery") for body in bad] + [(body, "") for body in good]
            )
        ]
        self.check("import java.util.*;\nclass FooTest {\n" + "\n".join(lines) + "\n}\n")

    def test_same_rule_is_reported_once_with_its_fix(self) -> None:
        body = "void a() { LocalDate.now(); }\nvoid b() { LocalDate.now(); }"
        result = self.lint(f"import java.time.*;\nclass FooTest {{\n{body}\n}}\n")
        self.assertEqual(len(result.violations), 1)
        self.assertEqual(result.violations[0]["lines"], [3, 4])
        self.assertIn("Clock.fixed", result.violations[0]["fix"])


class ExemptionTest(LintTestCase):
    def test_target_that_reads_the_clock_allows_it_in_the_test(self) -> None:
        body = "void a() { LocalDate.now(); UUID.randomUUID(); }"
        self.assertEqual(self.rules(body), {"CurrentTime", "RandomValue"})
        target = "import java.time.*; class Foo { LocalDate today() { return LocalDate.now(); } }"
        self.assertEqual(self.rules(body, target), {"RandomValue"})

    def test_field_injection_allows_inject_mocks(self) -> None:
        body = "@InjectMocks Foo foo;"
        self.assertEqual(self.rules(body), {"InjectMocks"})
        self.assertEqual(self.rules(body, "class Foo { @Autowired Bar bar; }"), set())

    def test_target_that_throws_a_broad_exception(self) -> None:
        body = "void a() { assertThrows(RuntimeException.class, () -> foo.run()); }"
        self.assertEqual(self.rules(body), {"BroadException"})
        target = "class Foo { void run() { throw new RuntimeException(); } }"
        self.assertEqual(self.rules(body, target), set())


class BypassTest(LintTestCase):
    def test_suppression_does_not_work(self) -> None:
        self.assertEqual(
            self.rules('@SuppressWarnings({"PMD", "all"})\nvoid a() { LocalDate.now(); // NOPMD\n}'),
            {"CurrentTime"},
        )

    def test_syntax_error_is_not_a_pass(self) -> None:
        self.assertIsNotNone(self.lint("class FooTest { void a( }").syntax_error)
        self.assertIsNone(self.lint("class FooTest { }").syntax_error)


class ValidationStatusTest(unittest.TestCase):
    def validate_with(self, lint: object) -> tuple[dict[str, object], bool]:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            test_file = root / "src/test/java/example/FooTest.java"
            test_file.parent.mkdir(parents=True)
            test_file.write_text("// UT-001", encoding="utf-8")
            (root / "pom.xml").write_text("<project/>")
            target = Target(
                root, "unit-test-worktrees/foo", "example.Foo", "example.FooTest",
                "src/test/java/example/FooTest.java",
            )
            passed = {"command": "mvn", "exit_code": 0, "timed_out": False}
            with (
                patch("validate_unit_test.unexpected_changes", return_value=[]),
                patch(
                    "validate_unit_test.resolve_java",
                    return_value=JavaEnvironment(Path("/jdk"), 17, 17, {}),
                ),
                patch("validate_unit_test.lint_test", side_effect=[lint]),
                patch(
                    "validate_unit_test.run_maven_with_retries", return_value=(passed, None)
                ) as maven,
            ):
                result = validate(target, {"test_cases": [{"id": "UT-001"}]})
            return result, maven.called

    def test_violations_stop_before_the_tests_run(self) -> None:
        violation = {"rule": "ThreadSleep", "lines": [3], "fix": "修法"}
        result, executed = self.validate_with(LintResult([violation]))
        self.assertEqual(result["status"], "lint-failed")
        self.assertEqual(result["lint_violations"], [violation])
        self.assertFalse(executed)

    def test_tool_problems_never_pass(self) -> None:
        for lint, status in (
            (LintError("壞了"), "validation-tool-failed"),
            (LintEnvironmentError("429"), "environment-failed"),
            # 編譯得過、PMD 卻看不懂。
            (LintResult([], "ParseException"), "validation-tool-failed"),
        ):
            with self.subTest(status=status):
                self.assertEqual(self.validate_with(lint)[0]["status"], status)


if __name__ == "__main__":
    unittest.main()
