from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

from java_environment import JavaEnvironment
from unit_test_lint import LintResult
from unit_test_mutation import (
    HINTS,
    JAVA_8_PIT_VERSION,
    OPERATORS,
    PIT_VERSION,
    MutationError,
    MutationNetworkError,
    same_switch_result,
)
from unit_test_rules import check_combinations, missing_outcomes
from validate_unit_test import (
    MAXIMUM_ATTEMPTS_VARIABLE,
    RequestError,
    Target,
    child_environment,
    run_maven,
    run_maven_with_retries,
    MutationRun,
    run_mutation,
    surefire_failures,
    maven_test_environment,
    Recorded,
    recorded_combinations,
    executed_case_methods,
    unexpected_changes,
    validate,
    validate_attempt,
)
from unit_test_worktree import (
    WorktreeError,
    brief_file,
    read_validations,
    resolve_worktree,
    validation_log,
    write_record,
)

JAVA = JavaEnvironment(Path("/jdk"), 17, 17, {})
CASES = {
    "test_cases": [
        {"id": "UT-001", "scenario": "s", "expected": "e", "evidence": "目前實作：x"}
    ]
}


def foo_target(root: Path) -> Target:
    return Target(
        root,
        "unit-test-worktrees/foo",
        "example.Foo",
        "example.FooTest",
        "src/test/java/example/FooTest.java",
    )


def write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


class ValidateUnitTestDiagnosticsTest(unittest.TestCase):
    def setUp(self) -> None:
        # 這組測試只看 Maven 失敗診斷，暫存目錄不是 Git 工作樹。
        for name, value in (
            ("unexpected_changes", []),
            ("resolve_java", JAVA),
            ("run_lint", LintResult([])),
        ):
            patcher = patch(f"validate_unit_test.{name}", return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write_report(self, root: Path) -> None:
        report_directory = root / "target/surefire-reports"
        report_directory.mkdir(parents=True)
        (report_directory / "TEST-example.FooTest.xml").write_text(
            """<testsuite tests=\"2\" failures=\"1\" errors=\"1\">
              <testcase classname=\"example.FooTest\" name=\"assertion\">
                <failure type=\"org.opentest4j.AssertionFailedError\" message=\"expected: &lt;10&gt; but was: &lt;9&gt;\">org.opentest4j.AssertionFailedError: expected: &lt;10&gt; but was: &lt;9&gt;
                  at example.FooTest.assertion(FooTest.java:12)
                  at org.junit.jupiter.api.Assertions.assertEquals(Assertions.java:1)
                </failure>
                <system-out><![CDATA[input customerId=customer-42
]]></system-out>
                <system-err><![CDATA[inventoryGateway response=OUT_OF_STOCK
]]></system-err>
              </testcase>
              <testcase classname=\"example.FooTest\" name=\"runtime\">
                <error type=\"java.lang.IllegalStateException\" message=\"runtime problem\">java.lang.IllegalStateException: runtime problem
                  at example.Foo.doThing(Foo.java:87)
                  at example.FooTest.runtime(FooTest.java:20)
                </error>
                <system-err><![CDATA[paymentGateway response=timeout
]]></system-err>
              </testcase>
              <testcase classname="example.FooTest" name="noMessage">
                <error type="java.lang.IllegalStateException">java.lang.IllegalStateException
                  at example.FooTest.noMessage(FooTest.java:30)
                </error>
                <system-err><![CDATA[setup repository connection=closed
]]></system-err>
              </testcase>
            </testsuite>""",
            encoding="utf-8",
        )

    def test_surefire_summary_keeps_only_agent_relevant_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_report(root)

            result = surefire_failures(root, "example.FooTest", "example.Foo")

            self.assertNotIn("reports", result)
            self.assertEqual(len(result["failures"]), 3)
            self.assertEqual(result["failures"][0]["test_class"], "example.FooTest")
            self.assertEqual(result["failures"][0]["kind"], "assertion-failure")
            self.assertEqual(result["failures"][0]["test_source"], "example.FooTest.assertion(FooTest.java:12)")
            self.assertEqual(result["failures"][0]["system_out"], "input customerId=customer-42\n")
            self.assertEqual(result["failures"][0]["system_err"], "inventoryGateway response=OUT_OF_STOCK\n")
            self.assertNotIn("exception", result["failures"][0])
            self.assertEqual(result["failures"][1]["kind"], "runtime-error")
            self.assertEqual(result["failures"][1]["test_source"], "example.FooTest.runtime(FooTest.java:20)")
            self.assertEqual(result["failures"][1]["target_source"], "example.Foo.doThing(Foo.java:87)")
            self.assertEqual(result["failures"][1]["system_err"], "paymentGateway response=timeout\n")
            self.assertIsNone(result["failures"][2]["message"])
            self.assertEqual(result["failures"][2]["system_err"], "setup repository connection=closed\n")
            self.assertNotIn("org.junit.jupiter.api.Assertions", str(result))

    def test_surefire_failure_names_the_root_cause_and_the_project_code_it_passed(self) -> None:
        outer = """java.lang.ExceptionInInitializerError
	at example.FooTest.setUp(FooTest.java:9)
	Suppressed: java.lang.NoClassDefFoundError: Could not initialize class example.Settings"""
        cause = """Caused by: java.lang.NullPointerException: key can't be null
	at java.base/java.lang.System.getProperty(System.java:964)
	at example.Paths.home(Paths.java:7)
	at org.slf4j.LoggerFactory.getLogger(LoggerFactory.java:363)
	at example.Settings.&lt;clinit&gt;(Settings.java:4)
	... 1 more"""
        circular = "\n\tCaused by: [CIRCULAR REFERENCE: java.lang.NullPointerException: key can't be null]"
        for stack in (f"{outer}\n{cause}", f"{outer}\n{cause}{circular}"):
            with self.subTest(stack=stack), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                for name in ("Paths", "Settings"):
                    write(root / f"target/classes/example/{name}.class", "")
                write(
                    root / "target/surefire-reports/TEST-example.FooTest.xml",
                    '<testsuite><testcase classname="example.FooTest" name="a">'
                    f'<error type="java.lang.ExceptionInInitializerError">{stack}</error></testcase></testsuite>',
                )
                (failure,) = surefire_failures(root, "example.FooTest", "example.Foo")["failures"]
                self.assertEqual(
                    failure["cause"],
                    {
                        "exception": "java.lang.NullPointerException: key can't be null",
                        "project_frames": [
                            "example.Paths.home(Paths.java:7)",
                            "example.Settings.<clinit>(Settings.java:4)",
                        ],
                    },
                )

    def test_compiled_classes_are_reused_only_when_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = Target(root, "unit-test-worktrees/foo", "example.Foo", "example.FooTest", "src/test/java/example/FooTest.java")
            compiled, old_test = root / "target/classes/example/Foo.class", root / "target/test-classes/Old.class"
            clean: list[bool] = []
            errors = ["", "", "", "broken plugin", "", "FooTest.java:[3,1] cannot find symbol"]

            def maven(*_args: object) -> dict[str, object]:
                clean.append(not compiled.exists())
                self.assertFalse(old_test.exists())
                write(compiled, "compiled")
                write(old_test, "old")
                error = errors[len(clean) - 1]
                return {"exit_code": int(bool(error)), "maven_errors": error, "output": ""}

            with patch("validate_unit_test.run_maven", side_effect=maven):
                for change in (None, None, "tampered", None, None):
                    if change:
                        compiled.write_text(change, encoding="utf-8")
                    run_maven_with_retries(target, JAVA, build_record=root / "build.sha256")
            # 第一次、被改過、沿用後不明原因失敗時全部重編；測試檔自己編譯失敗不必。
            self.assertEqual(clean, [True, False, True, False, True, False])

    def test_validate_uses_surefire_failures_for_test_failures(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            test_file = root / "src/test/java/example/FooTest.java"
            test_file.parent.mkdir(parents=True)
            test_file.write_text("// UT-001\n", encoding="utf-8")
            self.write_report(root)
            target = Target(root, "unit-test-worktrees/foo", "example.Foo", "example.FooTest", "src/test/java/example/FooTest.java")

            def failed_maven(*_args: object, **_kwargs: object) -> dict[str, object]:
                self.write_report(root)
                return {"command": "mvn test", "exit_code": 1, "timed_out": False, "maven_errors": "[ERROR] test failed", "output": ""}

            with patch(
                "validate_unit_test.run_maven",
                side_effect=failed_maven,
            ):
                result = validate(
                    target,
                    {"test_cases": [{"id": "UT-001", "scenario": "s", "expected": "e", "evidence": "目前實作：x"}]},
                )

            self.assertEqual(result["status"], "test-failed")
            self.assertEqual(result["diagnostic_field"], "surefire_failures")
            self.assertNotIn("maven_errors", result)
            self.assertNotIn("validation", result)

    def test_validate_uses_maven_failure_without_surefire_report(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            test_file = root / "src/test/java/example/FooTest.java"
            test_file.parent.mkdir(parents=True)
            test_file.write_text("// UT-001\n", encoding="utf-8")
            target = Target(root, "unit-test-worktrees/foo", "example.Foo", "example.FooTest", "src/test/java/example/FooTest.java")

            with patch(
                "validate_unit_test.run_maven",
                return_value={"command": "mvn test", "exit_code": 1, "timed_out": False, "maven_errors": "[ERROR] cannot find symbol", "output": "[ERROR] cannot find symbol"},
            ):
                result = validate(
                    target,
                    {"test_cases": [{"id": "UT-001", "scenario": "s", "expected": "e", "evidence": "目前實作：x"}]},
                )

            self.assertEqual(result["status"], "maven-failed")
            self.assertEqual(result["diagnostic_field"], "maven_errors")

    def test_validate_prioritizes_timeout_over_other_failure_diagnostics(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            test_file = root / "src/test/java/example/FooTest.java"
            test_file.parent.mkdir(parents=True)
            test_file.write_text("// UT-001\n", encoding="utf-8")
            self.write_report(root)
            target = Target(root, "unit-test-worktrees/foo", "example.Foo", "example.FooTest", "src/test/java/example/FooTest.java")

            with patch(
                "validate_unit_test.run_maven",
                return_value={
                    "command": "mvn test",
                    "exit_code": 124,
                    "timed_out": True,
                    "maven_errors": "[ERROR] process still running",
                },
            ):
                result = validate(
                    target,
                    {"test_cases": [{"id": "UT-001", "scenario": "s", "expected": "e", "evidence": "目前實作：x"}]},
                )

            self.assertEqual(result["status"], "validation-timeout")
            self.assertEqual(result["validation"]["timed_out"], True)
            self.assertNotIn("diagnostic_field", result)
            self.assertNotIn("surefire_failures", result)
            self.assertNotIn("maven_errors", result)


class UnexpectedChangesTest(unittest.TestCase):
    def test_only_the_candidate_test_file_may_change(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = foo_target(root)
            source = root / "src/main/java/example/Foo.java"
            write(source, "class Foo {}\n")
            git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
            for arguments in (
                ["init", "--quiet"],
                ["add", "--all"],
                ["-c", "commit.gpgSign=false", "commit", "--quiet", "-m", "base"],
            ):
                subprocess.run([*git, *arguments], cwd=root, check=True)

            write(root / target.test_file, "// UT-001\n")
            self.assertEqual(unexpected_changes(target), [])

            write(source, "class Foo { int changed; }\n")
            write(root / "src/test/java/example/額外Test.java", "")
            with patch("validate_unit_test.run_maven") as maven:
                result = validate(target, CASES)

            self.assertEqual(result["status"], "unexpected-file-changes")
            self.assertEqual(
                sorted(result["unexpected_files"]),
                ["src/main/java/example/Foo.java", "src/test/java/example/額外Test.java"],
            )
            maven.assert_not_called()


ALL_DETECTED = MutationRun(0, {"total": 5, "detected": 5, "timed_out": 0, "survived": 0}, [])


class MutationStatusTest(unittest.TestCase):
    def validate_with(
        self,
        mutation: object,
        methods: list[dict[str, object]] | None = None,
        case_methods: dict[str, list[str]] = {"UT-001": ["works"]},  # noqa: B006 - 不會被改動
        **data: object,
    ) -> dict[str, object]:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = foo_target(root)
            write(root / target.test_file, "// UT-001\n")
            behavior = (
                {"side_effect": mutation}
                if isinstance(mutation, Exception)
                else {"return_value": mutation}
            )
            with (
                patch("validate_unit_test.unexpected_changes", return_value=[]),
                patch("validate_unit_test.resolve_java", return_value=JAVA),
                patch("validate_unit_test.run_lint", return_value=LintResult([])),
                patch(
                    "validate_unit_test.run_maven",
                    return_value={"command": "mvn test", "exit_code": 0, "timed_out": False, "maven_errors": ""},
                ),
                patch(
                    "validate_unit_test.surefire_summary",
                    return_value={"tests": 1, "skipped": 0, "reports": ["TEST-example.FooTest.xml"]},
                ),
                patch("validate_unit_test.executed_case_methods", return_value=case_methods),
                patch("validate_unit_test.recorded_combinations", return_value=Recorded(methods or [], [])),
                patch("validate_unit_test.coverage_summary", return_value={"passed": True}),
                patch("validate_unit_test.run_mutation", **behavior),
            ):
                return validate(target, {**CASES, **data})

    def test_survivors_block_validation(self) -> None:
        survivor = {"line": 3, "operator": "界線值", "original": "a > b", "mutated": "a >= b", "hint": "h"}
        result = self.validate_with(
            MutationRun(0, {"total": 5, "detected": 4, "timed_out": 0, "survived": 1}, [survivor])
        )
        self.assertEqual(result["status"], "mutation-survived")
        self.assertEqual(result["mutation_survivors"], [survivor])
        self.assertEqual(result["validation"]["mutation"]["survived"], 1)

    def test_all_detected_passes(self) -> None:
        result = self.validate_with(ALL_DETECTED)
        self.assertEqual(result["status"], "validation-passed")

    def test_ci_lists_missing_combinations_and_still_runs_mutation_tests(self) -> None:
        method = {
            "method": "move", "line": 3,
            "parameters": ["boolean", "boolean"],
            "types": ["boolean", "boolean"],
            "constants": [["false", "true"]] * 2,
            "observed": [["false", "false"]],
        }
        result = self.validate_with(ALL_DETECTED, [method])
        self.assertEqual(result["status"], "combinations-not-covered")
        result = self.validate_with(ALL_DETECTED, [method], combinations_required=False)
        self.assertEqual(result["status"], "validation-passed")
        self.assertEqual(result["validation"]["combinations"]["missing"][0]["missing_count"], 3)

    def test_case_id_must_belong_to_an_executed_test(self) -> None:
        result = self.validate_with(ALL_DETECTED, case_methods={})
        self.assertEqual(result["status"], "test-case-not-executed")
        self.assertEqual(result["missing_test_cases"], ["UT-001"])

    def test_tool_problems_never_pass(self) -> None:
        for exit_code, status in ((124, "mutation-timeout"), (130, "cancelled")):
            stopped = ALL_DETECTED._replace(exit_code=exit_code)
            self.assertEqual(self.validate_with(stopped)["status"], status)
        self.assertEqual(
            self.validate_with(RequestError("x"))["status"], "mutation-tool-failed"
        )
        self.assertEqual(
            self.validate_with(MutationNetworkError("429"))["status"], "environment-failed"
        )


class AttemptLimitTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        subprocess.run(["git", "init", "--quiet"], cwd=root, check=True)
        self.target = foo_target(root)

    def attempt(self, outcome: object, maximum: str = "2") -> tuple[dict[str, object], int]:
        behavior = (
            {"side_effect": outcome} if isinstance(outcome, Exception) else {"return_value": outcome}
        )
        with (
            patch.dict(os.environ, {MAXIMUM_ATTEMPTS_VARIABLE: maximum}),
            patch("validate_unit_test.validate", **behavior) as mocked,
        ):
            return validate_attempt(self.target, CASES), mocked.call_count

    def records(self) -> list[dict[str, object]]:
        return read_validations(self.target.worktree)

    def test_stops_before_validating_once_the_limit_is_reached(self) -> None:
        first, _ = self.attempt({"status": "maven-failed"})
        second, _ = self.attempt(RequestError("候選測試缺少案例編號"))
        third, calls = self.attempt({"status": "validation-passed"})

        self.assertEqual(first["attempts"], {"used": 1, "maximum": 2, "remaining": 1})
        self.assertEqual(second["status"], "validation-failed")
        self.assertEqual(second["attempts"]["remaining"], 0)
        self.assertEqual(third["status"], "attempt-limit-reached")
        self.assertEqual(calls, 0)
        self.assertEqual(
            [(item["attempt"], item["status"]) for item in self.records()],
            [(1, "maven-failed"), (2, "validation-failed")],
        )

        raised, calls = self.attempt({"status": "validation-passed"}, maximum="3")
        self.assertEqual((raised["status"], calls), ("validation-passed", 1))

    def test_cancelled_run_does_not_use_an_attempt(self) -> None:
        self.attempt({"status": "cancelled"})
        result, _ = self.attempt({"status": "test-failed"})
        self.assertEqual(result["attempts"]["used"], 1)

    def test_environment_failures_are_free_but_not_endless(self) -> None:
        for _ in range(4):
            result, _ = self.attempt({"status": "environment-failed"})
            self.assertEqual(result["attempts"]["used"], 0)
        result, calls = self.attempt({"status": "validation-passed"})
        self.assertEqual((result["status"], calls), ("attempt-limit-reached", 0))

    def test_previous_cases_cannot_be_dropped(self) -> None:
        cases = {"test_cases": [*CASES["test_cases"], {**CASES["test_cases"][0], "id": "UT-002"}]}
        with patch("validate_unit_test.validate", return_value={"status": "test-failed"}):
            validate_attempt(self.target, cases)
        result, calls = self.attempt({"status": "validation-passed"})
        self.assertEqual((result["status"], calls), ("test-cases-removed", 0))
        self.assertEqual(result["removed_test_cases"], ["UT-002"])

    def test_every_brief_rule_needs_a_test_or_a_reason(self) -> None:
        rules = [
            {"id": f"R-0{n}", "rule": f"規則 {n}", "source": "docs/a.md:1", "basis": "spec", "combinations": []}
            for n in (1, 2, 3)
        ]
        write_record(brief_file(self.target.worktree), {"rules": rules})
        issue = {"rule_id": "R-02", "kind": "incorrect", "reason": "規格寫的是另一個數字"}

        def attempt(rule_ids: list[str]) -> dict[str, object]:
            data = {
                "test_cases": [{**CASES["test_cases"][0], "rule_ids": rule_ids}],
                "rule_issues": [issue],
            }
            with patch("validate_unit_test.validate", return_value={"status": "validation-passed"}):
                return validate_attempt(self.target, data)

        result = attempt(["R-01", "R-09"])
        self.assertEqual(result["status"], "rules-not-covered")
        self.assertEqual(
            result["missing_rules"], [{"rule_id": "R-03", "rule": "規則 3", "source": "docs/a.md:1"}]
        )
        self.assertEqual(result["unknown_rule_ids"], ["R-09"])
        self.assertEqual(result["attempts"]["used"], 0)

        self.assertEqual(attempt(["R-01", "R-03"])["status"], "validation-passed")
        self.assertEqual(self.records()[-1]["rule_issues"], [{**issue, "rule": "規則 2"}])

        write_record(brief_file(self.target.worktree), {"rules": rules[:1]})
        self.assertEqual(attempt(["R-01"])["status"], "brief-changed")

    def test_complete_output_is_archived_outside_the_worktree(self) -> None:
        write(self.target.worktree / self.target.test_file, "// UT-001\n")
        self.attempt({"status": "maven-failed", "maven_output": "x" * 9_000})
        directory = validation_log(self.target.worktree).parent / "opencode-unit-test-output/001"
        self.assertEqual(len((directory / "maven.log").read_text(encoding="utf-8")), 9_000)
        self.assertEqual((directory / "FooTest.java").read_text(encoding="utf-8"), "// UT-001\n")
        saved = json.loads((directory / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "maven-failed")

    def test_record_keeps_measurements_for_comparison(self) -> None:
        mutation = {"total": 5, "detected": 4, "timed_out": 0, "survived": 1}
        self.attempt(
            {
                "status": "mutation-survived",
                "validation": {
                    "candidate_tests": {"tests": 9},
                    "coverage": {"percent": 95.5},
                    "mutation": mutation,
                },
            }
        )
        record = self.records()[0]
        self.assertEqual(record["tests"], 9)
        self.assertEqual(record["line_coverage_percent"], 95.5)
        self.assertEqual(record["mutation"], mutation)

    def test_invalid_limit_is_rejected(self) -> None:
        for value in ("0", "-1", "many"):
            with self.assertRaisesRegex(RequestError, MAXIMUM_ATTEMPTS_VARIABLE):
                self.attempt({"status": "validation-passed"}, maximum=value)


class ChildEnvironmentTest(unittest.TestCase):
    SECRETS = {
        "GH_TOKEN": "secret",
        "GITLAB_TOKEN": "secret",
        "AZURE_DEVOPS_EXT_PAT": "secret",
        "OPENROUTER_API_KEY": "secret",
        "MVNW_PASSWORD": "secret",
    }

    def test_only_needed_variables_are_passed(self) -> None:
        needed = {"PATH": "/bin", "https_proxy": "http://proxy", "MAVEN_OPTS": "-Xmx1g"}
        with patch.dict(os.environ, {**self.SECRETS, **needed}, clear=True):
            self.assertEqual(child_environment(), {**needed, "CI": "true", "TERM": "dumb"})
        extra = {"UNIT_TEST_ENV_PASSTHROUGH": "NEXUS_USER, NEXUS_PASS", "NEXUS_PASS": "x"}
        with patch.dict(os.environ, {**self.SECRETS, **extra}, clear=True):
            self.assertEqual(child_environment(), {"NEXUS_PASS": "x", "CI": "true", "TERM": "dumb"})

    def test_maven_process_cannot_see_credentials(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write(root / "pom.xml", "<project/>")
            write(root / "mvnw", "#!/bin/sh\nenv > seen.txt\n")
            (root / "mvnw").chmod(0o755)
            with patch.dict(os.environ, self.SECRETS):
                run_maven(root, "example.FooTest", JAVA)
            seen = (root / "seen.txt").read_text(encoding="utf-8")
        self.assertIn("PATH=", seen)
        self.assertIn("JAVA_HOME=/jdk\n", seen)
        self.assertNotIn("secret", seen)


class EnvironmentRetryTest(unittest.TestCase):
    FAILED_DOWNLOAD = "wget: Failed to fetch https://repo.maven.apache.org/maven.zip"

    def run_with(self, *outputs: str) -> tuple[dict[str, object], int]:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = foo_target(root)
            write(root / target.test_file, "// UT-001\n")
            results = [
                {
                    "command": "mvn test",
                    "exit_code": 1,
                    "timed_out": False,
                    "maven_errors": "\n".join(x for x in output.splitlines() if "[ERROR]" in x),
                    "output": output,
                }
                for output in outputs
            ]
            with (
                patch("validate_unit_test.unexpected_changes", return_value=[]),
                patch("validate_unit_test.resolve_java", return_value=JAVA),
                patch("validate_unit_test.run_lint", return_value=LintResult([])),
                patch("validate_unit_test.time.sleep"),
                patch("validate_unit_test.run_maven", side_effect=results) as maven,
            ):
                return validate(target, CASES), maven.call_count

    def test_download_failure_is_retried_and_reported_with_its_cause(self) -> None:
        result, calls = self.run_with(*[self.FAILED_DOWNLOAD] * 3)
        self.assertEqual((result["status"], calls), ("environment-failed", 3))
        self.assertIn("Failed to fetch", str(result["message"]))

    def test_recovered_download_continues_with_the_real_result(self) -> None:
        compile_error = "[ERROR] /p/FooTest.java:[3,5] cannot find symbol"
        result, calls = self.run_with(self.FAILED_DOWNLOAD, compile_error)
        self.assertEqual((result["status"], calls), ("maven-failed", 2))

    def test_test_problem_is_not_retried(self) -> None:
        output = "[ERROR] /p/FooTest.java:[3,5] cannot find symbol\nConnection refused"
        result, calls = self.run_with(output)
        self.assertEqual((result["status"], calls), ("maven-failed", 1))

    def test_unknown_failure_keeps_the_output(self) -> None:
        result, _ = self.run_with("Segmentation fault")
        self.assertEqual(result["status"], "validation-tool-failed")
        self.assertEqual(result["maven_output"], "Segmentation fault")


class ResolveWorktreeTest(unittest.TestCase):
    def test_only_worktrees_directly_inside_the_directory_are_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary).resolve()
            root = repo / "unit-test-worktrees"
            write(repo / ".git/config", "")
            write(root / "foo-1/.git", "gitdir: x")
            write(root / "plain/file", "")
            (root / "link").symlink_to(repo)

            self.assertEqual(
                resolve_worktree(repo, "unit-test-worktrees/foo-1"), root / "foo-1"
            )
            for value in ("..", ".", "missing", "plain", "link", "foo-1/src", "../.."):
                with self.subTest(value=value), self.assertRaises(WorktreeError):
                    resolve_worktree(repo, f"unit-test-worktrees/{value}")

    def test_project_opened_through_a_symbolic_link(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            write(root / "real/unit-test-worktrees/foo-1/.git", "gitdir: x")
            (root / "linked").symlink_to(root / "real")
            self.assertEqual(
                resolve_worktree(root / "linked", "unit-test-worktrees/foo-1"),
                root / "real/unit-test-worktrees/foo-1",
            )


@unittest.skipUnless(shutil.which("javac"), "需要 JDK")
class CaseLocationTest(unittest.TestCase):
    def test_case_id_must_be_next_to_an_executed_method(self) -> None:
        source = """package example;
            // UT-001
            class FooTest {
                // UT-002
                private int field;

                // UT-003: 註解
                @Test
                void commented() {}

                @ParameterizedTest
                @DisplayName("UT-004 名稱")
                void named(int value) {}

                // UT-005
                void notATest() {}

                @Nested
                class Inner {
                    @Test
                    void inside() { /* UT-006 */ }
                }
                // UT-007
            }
            """
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = foo_target(root)
            write(root / target.test_file, source)
            java_home = Path(shutil.which("javac") or "").resolve().parents[1]
            write(
                root / "target/surefire-reports/r.xml",
                f'<testsuite><properties><property name="java.home" value="{java_home}"/>'
                '<property name="surefire.test.class.path" value="/m/junit-platform-launcher-1.jar"/>'
                '</properties><testcase name="commented"/><testcase name="named(int)[1]"/>'
                '<testcase name="inside"/></testsuite>',
            )
            self.assertEqual(
                executed_case_methods(target, ["r.xml"]),
                {"UT-003": ["commented"], "UT-004": ["named"], "UT-006": ["inside"]},
            )


def junit_jars() -> list[Path]:
    """從本機 Maven 儲存庫找出同一組 JUnit；尚未執行過 Maven 時回傳空清單。"""
    repository = Path.home() / ".m2/repository"
    platform = repository / "org/junit/platform"
    for launcher in sorted(platform.glob("junit-platform-launcher/*/*.jar"), reverse=True):
        version = launcher.parent.name
        jupiter = "5" + version[1:]
        jars = [
            platform / f"junit-platform-engine/{version}/junit-platform-engine-{version}.jar",
            platform / f"junit-platform-commons/{version}/junit-platform-commons-{version}.jar",
            *(
                repository / f"org/junit/jupiter/{name}/{jupiter}/{name}-{jupiter}.jar"
                for name in ("junit-jupiter-api", "junit-jupiter-engine")
            ),
            *sorted(repository.glob("org/opentest4j/opentest4j/*/*.jar"))[-1:],
            *sorted(repository.glob("org/apiguardian/apiguardian-api/*/*.jar"))[-1:],
        ]
        if len(jars) == 6 and all(jar.is_file() for jar in jars):
            return jars
    return []


FOO = """package example;

import java.math.BigDecimal;
import java.math.RoundingMode;

public final class Foo {
    public interface Port { void release(String id); void save(String id); }

    private final Port port;

    public Foo(Port port) { this.port = port; }

    public BigDecimal fee(BigDecimal amount, boolean declined, String id) {
        if (amount.signum() < 0) {
            throw new IllegalArgumentException("negative");
        }
        if (declined) {
            port.release(id);
        }
        port.save(id);
        return amount.setScale(2, RoundingMode.HALF_UP);
    }
}
"""

FOO_TEST = """package example;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

import java.math.BigDecimal;
import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.Test;

class FooTest {
    private final List<String> calls = new ArrayList<>();
    private final Foo foo = new Foo(new Foo.Port() {
        public void release(String id) { calls.add("release"); }
        public void save(String id) { calls.add(SAVED); }
    });

    @Test
    void rejectsNegative() {
        assertThrows(IllegalArgumentException.class, () -> foo.fee(new BigDecimal("-0.01"), false, "A"));
    }

    @Test
    void declined() {
        foo.fee(BigDecimal.ONE, true, "A");
        assertEquals("release", calls.get(0));
    }

    @Test
    void accepted() {
        assertEquals(new BigDecimal("FEE"), foo.fee(new BigDecimal("RAW"), false, "A"));
        EXTRA
    }
}
"""


@unittest.skipUnless(shutil.which("javac") and junit_jars(), "需要 JDK 與本機 Maven 儲存庫的 JUnit 5")
class MutationToolTest(unittest.TestCase):
    def mutate(self, test_source: str, jacoco: str = "<report/>") -> MutationRun:
        return self.run_tool(run_mutation, test_source, jacoco)

    def run_tool(
        self, tool: Callable[[Target, str], Any], test_source: str, jacoco: str = "<report/>"
    ) -> Any:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = foo_target(root)
            source = root / "src/main/java/example/Foo.java"
            write(source, FOO)
            write(root / target.test_file, test_source)
            classes = root / "target/classes"
            classes.mkdir(parents=True)
            jars = [str(jar) for jar in junit_jars()]
            subprocess.run(
                ["javac", "-g", "-cp", os.pathsep.join(jars), "-d", str(classes), str(source), str(root / target.test_file)],
                check=True,
                capture_output=True,
            )
            java_home = Path(shutil.which("javac") or "").resolve().parents[1]
            classpath = os.pathsep.join([str(classes), *jars])
            write(
                root / "target/surefire-reports/TEST-example.FooTest.xml",
                f'<testsuite><properties><property name="java.home" value="{java_home}"/>'
                f'<property name="surefire.test.class.path" value="{classpath}"/></properties></testsuite>',
            )
            write(root / "target/site/jacoco/jacoco.xml", jacoco)
            result = tool(target, "TEST-example.FooTest.xml")
            self.assertEqual(source.read_text(encoding="utf-8"), FOO)
            return result

    def test_weak_tests_are_reported_with_the_missing_behavior(self) -> None:
        weak = (
            FOO_TEST.replace("SAVED", '"save"').replace("FEE", "5.00").replace("RAW", "5.00025").replace("EXTRA", "")
        )
        result = self.mutate(weak)
        found = {(item["operator"], item["line"]) for item in result.survivors}
        self.assertEqual(
            found,
            {
                ("界線值", 14),
                ("忽略條件", 17),
                ("傳入參數", 18),
                ("移除呼叫", 20),
                ("傳入參數", 20),
                ("取位方式", 21),
            },
        )
        self.assertEqual(result.summary["detected"] + result.summary["survived"], result.summary["total"])

    def test_strong_tests_detect_every_change(self) -> None:
        strong = (
            FOO_TEST.replace('calls.add("release")', 'calls.add("release " + id)')
            .replace('assertEquals("release", calls.get(0))', 'assertEquals(List.of("release A", "save A"), calls)')
            .replace("SAVED", '"save " + id')
            .replace("FEE", "1.01")
            .replace("RAW", "1.005")
            .replace(
                "EXTRA",
                'assertEquals(List.of("save A"), calls);'
                ' assertEquals(new BigDecimal("0.00"), foo.fee(BigDecimal.ZERO, false, "A"));',
            )
        )
        result = self.mutate(strong)
        self.assertEqual(result.survivors, [])
        self.assertGreater(result.summary["total"], 0)

    def test_skipped_check_is_reported_when_no_test_reaches_it(self) -> None:
        source = """package example;

public final class Foo {
    public int limit(int value) {
        return checked(value);
    }

    private int checked(int value) {
        if (value < 0) {
            throw new IllegalArgumentException();
        }
        return value;
    }
}
"""
        test = """package example;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Test;

class FooTest {
    @Test
    void valid() {
        assertEquals(5, new Foo().limit(5));
    }
}
"""
        with patch.dict(globals(), {"FOO": source}):
            survivors = self.mutate(test).survivors
        self.assertIn(
            (5, "略過呼叫", "return checked(value);", "replaced call to example/Foo::checked with argument"),
            [(x["line"], x["operator"], x["original"], x["mutated"]) for x in survivors],
        )

    def test_missed_condition_is_identified_within_a_split_statement(self) -> None:
        source = """package example;

public final class Foo {
    public int limit(boolean locked, String old, String value) {
        if (locked && old == null // 還沒有單號（
                && value != null) {
            return 1;
        }
        return 0;
    }
}
"""
        test = """package example;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Test;

class FooTest {
    @Test
    void valid() {
        assertEquals(1, new Foo().limit(true, null, "a"));
        assertEquals(0, new Foo().limit(false, null, "a"));
        assertEquals(0, new Foo().limit(true, "a", "a"));
    }
}
"""
        with patch.dict(globals(), {"FOO": source}):
            survivors = self.mutate(test).survivors
        self.assertEqual(
            [(x["line"], x["original"], x["mutated"]) for x in survivors],
            [(
                5,
                "if (locked && old == null // 還沒有單號（ && value != null) {",
                "removed conditional - replaced equality check with true（第 3 個條件，共 3 個）",
            )],
        )

    def test_only_arguments_that_reached_the_target_are_recorded(self) -> None:
        source = """package example;

public final class Foo {
    public enum State { OPEN, CLOSED }

    public String next(State state, String note, boolean late) {
        return describe(state, late);
    }

    private String describe(State state, boolean late) { return state + ":" + late; }

    public int size(String text) { return text.length(); }
}
"""
        test = """package example;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Test;

class FooTest {
    @Test
    void open() {
        // Foo.State.CLOSED 只寫在註解裡，不算測過。
        assertEquals("OPEN:false", new Foo().next(Foo.State.OPEN, "a", false));
        assertEquals("OPEN:false", new Foo().next(Foo.State.OPEN, "b", false));
        assertEquals("null:true", new Foo().next(null, "b", true));
        assertEquals("OPEN:true", new Foo().next(Foo.State.OPEN, "a", true));
    }
}
"""
        with patch.dict(globals(), {"FOO": source}):
            methods = self.run_tool(recorded_combinations, test).methods
        self.assertEqual(
            [{key: method[key] for key in method if key not in ("objects", "echoes", "states", "calls")} for method in methods[:1]],
            [
                {
                    "method": "next",
                    "line": 6,
                    "parameters": ["state", "late"],
                    "types": ["example.Foo.State", "boolean"],
                    "constants": [["OPEN", "CLOSED"], ["false", "true"]],
                    "observed": [["OPEN", "false"], ["OPEN", "true"]],
                }
            ],
        )

    def test_exceptions_nobody_threw_on_purpose_are_recorded(self) -> None:
        source = """package example;

import java.math.BigDecimal;
import java.util.List;
import java.util.Objects;
import java.util.Optional;

public final class Foo {
    public int implicit(String text) {
        return text.length(); // 當機
    }
    public BigDecimal share(BigDecimal total, int people) {
        return total.divide(new BigDecimal(people)); // 當機
    }
    public Object first(List<?> items) { return items.get(0); } // 當機
    public int viaPrivate(String text) { return hidden(text); }
    private int hidden(String text) {
        return text.length(); // 當機
    }
    public int recovered(String text) {
        try { return inner(text); } catch (NullPointerException expected) { return -1; }
    }
    int inner(String text) { return text.length(); }
    public void explicit() { throw new NullPointerException("x"); }
    public void checked(Object value) { Objects.requireNonNull(value); }
    public Object present(Optional<?> value) { return value.orElseThrow(NullPointerException::new); }
    public void invalid() { throw new IllegalArgumentException(); }
    public int stubbed(List<?> items) { return items.size(); }
}
"""
        test = """package example;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

import java.math.BigDecimal;
import java.util.AbstractList;
import java.util.ArrayList;
import java.util.Optional;
import org.junit.jupiter.api.Test;

class FooTest {
    private final Foo foo = new Foo();

    @Test
    void crashes() {
        assertThrows(NullPointerException.class, () -> foo.implicit(null));
        assertThrows(ArithmeticException.class, () -> foo.share(BigDecimal.TEN, 3));
        assertThrows(IndexOutOfBoundsException.class, () -> foo.first(new ArrayList<>()));
        assertThrows(NullPointerException.class, () -> foo.viaPrivate(null));
    }

    @Test
    void deliberate() {
        assertEquals(-1, foo.recovered(null));
        assertThrows(NullPointerException.class, foo::explicit);
        assertThrows(NullPointerException.class, () -> foo.checked(null));
        assertThrows(NullPointerException.class, () -> foo.present(Optional.empty()));
        assertThrows(IllegalArgumentException.class, foo::invalid);
        assertThrows(UnsupportedOperationException.class, () -> foo.stubbed(new AbstractList<Object>() {
            @Override public Object get(int index) { return null; }
            @Override public int size() { return fail(); }
            private int fail() { throw new UnsupportedOperationException(); }
        }));
    }
}
"""
        with patch.dict(globals(), {"FOO": source}):
            crashes = self.run_tool(recorded_combinations, test).crashes
        lines = [number for number, line in enumerate(source.splitlines(), 1) if "// 當機" in line]
        self.assertEqual(
            [(item["location"], item["exception"], item["tests"]) for item in crashes],
            [
                (f"src/main/java/example/Foo.java:{line}", exception, ["crashes"])
                for line, exception in zip(
                    lines,
                    ("NullPointerException", "ArithmeticException", "IndexOutOfBoundsException", "NullPointerException"),
                    strict=True,
                )
            ],
        )

    def test_object_states_seen_by_methods_and_constant_rules_are_recorded(self) -> None:
        source = """package example;

import java.util.function.Predicate;

public final class Foo {
    public enum Kind { PLAIN, RARE }

    public static final class Info {
        private final Kind kind;

        Info(Kind kind) { this.kind = kind; }
    }

    public static final class Book {
        private final Info info;

        Book(Kind kind) { this.info = new Info(kind); }

        public boolean isRare() { return info.kind == Kind.RARE; }

        public boolean hasOwner() { throw new IllegalStateException(); }
    }

    public static final Predicate<Book> RULE = book -> {
        return !book.isRare();
    };

    private final boolean open;

    public Foo(boolean open) { this.open = open; }

    public boolean lend(Book book) { return open && RULE.test(book); }
}
"""
        test = """package example;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Test;

class FooTest {
    @Test
    void lend() {
        assertEquals(true, new Foo(true).lend(new Foo.Book(Foo.Kind.PLAIN)));
        assertEquals(false, new Foo(false).lend(new Foo.Book(Foo.Kind.RARE)));
    }
}
"""
        with patch.dict(globals(), {"FOO": source}):
            methods = self.run_tool(recorded_combinations, test).methods
        seen = {
            (method["method"], state["object"], state["property"], state["value"])
            for method in methods
            for state in method["states"]
        }
        self.assertEqual(
            seen,
            {
                # 前一個條件不成立時，規則就不會執行，因此沒有收到 RARE。
                ("RULE", "book", "info.kind", "PLAIN"),
                ("RULE", "book", "isRare()", "false"),
                ("isRare", "this", "info.kind", "PLAIN"),
                ("isRare", "this", "isRare()", "false"),
                ("lend", "book", "info.kind", "PLAIN"),
                ("lend", "book", "info.kind", "RARE"),
                ("lend", "book", "isRare()", "false"),
                ("lend", "book", "isRare()", "true"),
                ("lend", "this", "open", "true"),
                ("lend", "this", "open", "false"),
            },
        )

    def test_only_states_the_class_cares_about_are_required(self) -> None:
        source = """package example;

public final class Foo {
    public static final class Book {
        boolean rare;
        boolean damaged;
        boolean lost;
        boolean fragile;
        String title = "";
    }

    public static final class Problem extends RuntimeException {
        Problem(String message) { super(message + new Book().lost); }
    }

    public static final class Settings {
        static boolean open(String name) { return !new Book().fragile; }
    }

    private final Book first = new Book();

    public boolean lend(Book book) {
        if (!Settings.open("lend")) {
            throw new Problem("closed");
        }
        return !book.rare;
    }
    public String cancel(Book book) { return book.title; }

    @Override
    public String toString() { return "Foo" + first.damaged; }
}
"""
        test = """package example;

import org.junit.jupiter.api.Test;

class FooTest {
    @Test
    void reads() {
        new Foo().lend(new Foo.Book());
        new Foo().cancel(new Foo.Book());
    }
}
"""
        with patch.dict(globals(), {"FOO": source}):
            methods = self.run_tool(recorded_combinations, test).methods
        # cancel 不讀 rare，但誤加這個條件時要抓得到；其他的只在 toString、錯誤訊息或設定裡讀到。
        self.assertEqual(
            {m["method"]: {state["property"] for state in m["states"]} for m in methods if m["states"]},
            {"lend": {"rare", "first.rare"}, "cancel": {"rare", "first.rare"}},
        )

    def test_single_action_methods_only_require_states_they_read(self) -> None:
        source = """package example;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.function.Predicate;

public final class Foo {
    public abstract static class Record {
        protected boolean deleted;

        public boolean isDeleted() { return deleted; }
    }

    public interface Rule { boolean allows(Book book); }

    public static final class RareRule implements Rule {
        @Override
        public boolean allows(Book book) { return !book.rare; }
    }

    public static final class NewRule implements Predicate<Book> {
        @Override
        public boolean test(Book book) { return book.fresh; }
    }

    public static final class Owner extends Record {
        boolean vip;
    }

    public static final class Book extends Record implements Comparable<Book> {
        boolean rare;
        boolean fresh;
        boolean first;
        Owner owner = new Owner();

        boolean isLoose() { return !rare; }

        @Override
        public int compareTo(Book other) { return Boolean.compare(other.first, first); }
    }

    private final Rule rule = new RareRule();
    private final Predicate<Book> predicate = new NewRule();
    private static final Predicate<Book> STORED = book -> book.first;
    private static final List<Rule> RULES = List.of(book -> book.fresh);
    // 指向專案以外的方法，沒有類別檔可以追。
    private static final Predicate<String> EMPTY = String::isEmpty;

    private Object last;

    private void keep(Object value) { last = value; }

    public void move(Book book) { keep(book.owner); }
    public void deleted(Book book) { keep(book.isDeleted()); }
    public void byRule(Book book) { keep(rule.allows(book)); }
    public void byPredicate(Book book) { keep(predicate.test(book)); }
    public void byLambda(Book book) { keep(List.of(book).stream().anyMatch(item -> item.owner.vip)); }
    public void byStored(Book book) { keep(List.of(book).stream().anyMatch(STORED)); }
    public void byRules(Book book) { keep(RULES.get(0).allows(book)); }
    public void sorted(Book book) { keep(first(book)); }

    private static Book first(Book book) {
        List<Book> books = new ArrayList<>(List.of(book));
        Collections.sort(books);
        return books.get(0);
    }
}
"""
        test = """package example;

import org.junit.jupiter.api.Test;

class FooTest {
    @Test
    void reads() {
        Foo foo = new Foo();
        Foo.Book book = new Foo.Book();
        foo.move(book);
        foo.deleted(book);
        foo.byRule(book);
        foo.byPredicate(book);
        foo.byLambda(book);
        foo.byStored(book);
        foo.byRules(book);
        foo.sorted(book);
    }
}
"""
        with patch.dict(globals(), {"FOO": source}):
            methods = self.run_tool(recorded_combinations, test).methods
        expected: dict[str, set[str]] = {
            "move": set(),
            # owner 也有同一個上層欄位，但沒有人讀它的。
            "deleted": {"deleted", "isDeleted()"},
            # isLoose() 沒有被呼叫，但它的依據被讀了。
            # 看不出是哪一個實作，所以同一個介面的都算。
            "byRule": {"rare", "isLoose()", "fresh"},
            "byRules": {"rare", "isLoose()", "fresh"},
            "byPredicate": {"fresh", "first", "owner.vip"},
            "byStored": {"fresh", "first", "owner.vip"},
            "byLambda": {"owner.vip"},
            "sorted": {"first"},
        }
        seen: dict[str, set[str]] = {}
        for method in methods:
            if method["method"] in expected:
                seen[method["method"]] = {state["property"] for state in method["states"]}
                for call in method["calls"]:
                    self.assertEqual({state[1] for state in call["states"]}, seen[method["method"]])
        self.assertEqual(seen, expected)

    def test_getters_and_field_comparisons_are_not_checked_for_states(self) -> None:
        source = """package example;

public final class Foo {
    private final boolean open;

    public Foo(boolean open) { this.open = open; }

    public boolean open() { return open; }
    public boolean isOpen() { return this.open; } public boolean opened() { return isOpen(); }
    public String label() { return open ? "open" : "closed"; }
    public boolean open(boolean other) { return open; }
    public boolean sameValueAs(Foo other) { return other != null && open == other.open; }

    @Override
    public boolean equals(Object other) { return other instanceof Foo && sameValueAs((Foo) other); }

    public boolean equals(Foo other) { return open; }

    @Override
    public int hashCode() { return open ? 1 : 0; }

    @Override
    public String toString() { return label(); }

    private final Foo parent = null;
    private final Boolean late = null;
    public Foo parent() { return real(parent); }
    public Foo checkedParent() { return java.util.Objects.requireNonNull(this.parent); }
    public boolean early() { return isFalse(late); }
    public Boolean late() { return real(late); }
    public Foo other() { return real(parent.parent); }
    private static <T> T real(T value) { return value; }
    private static boolean isFalse(Boolean value) { return !value; }
}
"""
        test = """package example;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Test;

class FooTest {
    @Test
    void label() { assertEquals("open", new Foo(true).label()); }
}
"""
        with patch.dict(globals(), {"FOO": source}):
            methods = self.run_tool(recorded_combinations, test).methods
        self.assertEqual(
            [(method["method"], method["line"]) for method in methods],
            [("label", 10), ("open", 11), ("equals", 17), ("early", 29), ("late", 30), ("other", 31)],
        )

    def test_getter_with_a_default_is_not_asked_for_impossible_results(self) -> None:
        source = """package example;

public final class Foo {
    private final Boolean open;
    private final boolean late;

    public Foo(Boolean open, boolean late) { this.open = open; this.late = late; }

    public Boolean byIf() { if (open == null) { return false; } return open; }
    public Boolean byThis() { if (null != this.open) return this.open; return false; }
    public Boolean byChoice() { return (open == null) ? Boolean.FALSE : open; }
    public boolean isOpen() { return byIf(); }

    public Boolean swapped() { return open == null ? open : Boolean.FALSE; }
    public Boolean other() { if (open == null) { return false; } return late; }
    public Boolean both() { if (open == null || late) { return false; } return open; }
    public Boolean argument(Boolean open) { if (open == null) { return false; } return open; }
}
"""
        test = """package example;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Test;

class FooTest {
    @Test
    void byIf() {
        assertEquals(true, new Foo(true, false).byIf());
        assertEquals(false, new Foo(false, false).byIf());
        assertEquals(false, new Foo(null, true).byIf());
    }
}
"""
        with patch.dict(globals(), {"FOO": source}):
            methods = self.run_tool(recorded_combinations, test).methods
        self.assertEqual(
            {method["method"]: method["echoes"] for method in methods if method["echoes"]},
            {name: ["open", "isOpen()"] if name == "byIf" else ["open"] for name in ("byIf", "byThis", "byChoice")},
        )
        # late 和結果無關，仍要看到它搭配 true，才抓得到多加的條件。
        missing = [
            line.split("：")[1]
            for item in check_combinations(None, methods, [])[1]
            if "byIf()" in item["name"]
            for line in item["missing"]
        ]
        self.assertEqual(missing, ["late = true 時沒有出現過「回傳 true」"])

    def test_state_that_only_happens_to_change_with_the_returned_field_is_still_checked(self) -> None:
        method = {
            "method": "getOpen", "line": 1, "parameters": [], "objects": ["this"], "echoes": ["open"],
            "calls": [
                {"outcome": f"回傳 {value}", "states": [["this", "open", value], ["this", "late", value]],
                 "details": ["this.open", value, "this.late", value, "this.size", value]}
                for value in ("false", "true")
            ],
        }
        self.assertEqual(
            missing_outcomes(method, False),
            {"this": ["late = false 時沒有出現過「回傳 true」", "late = true 時沒有出現過「回傳 false」"]},
        )

    def test_states_that_changed_together_are_listed_in_one_line(self) -> None:
        def call(outcome: str, retired: str, size: str) -> dict[str, Any]:
            people = ("changedBy", "creator", "voidedBy")
            states = [["this", f"{name}.retired", retired] for name in people]
            return {
                "outcome": outcome,
                "states": states,
                "details": [text for target, name, value in states for text in (f"{target}.{name}", value)]
                + ["this.size", size],
            }

        method = {"method": "getName", "line": 1, "parameters": [], "objects": ["this"]}
        calls = [call("回傳 null", "false", "0"), call("回傳值", "false", "1"), call("回傳值", "true", "2")]
        self.assertEqual(
            missing_outcomes({**method, "calls": calls}, False),
            {"this": ["changedBy.retired、creator.retired、voidedBy.retired = true 時沒有出現過「回傳 null」"]},
        )
        # 照著一起換一次就補齊，不會再冒出下一個。
        calls.append(call("回傳 null", "true", "3"))
        self.assertEqual(missing_outcomes({**method, "calls": calls}, False), {})

    def lending(self, body: str) -> list[str]:
        source = """package example;

import java.time.Instant;
import java.util.UUID;
import java.util.function.Supplier;

public final class Foo {
    public enum Kind { PLAIN, RARE }

    public static final class Book {
        private final UUID id = UUID.randomUUID();
        private final String code = UUID.randomUUID().toString();
        private final Instant created = Instant.now();
        private final java.util.Date updated = new java.util.Date();
        private final java.time.LocalDateTime local = java.time.LocalDateTime.now();
        private final Kind kind;
        private final int copies;

        public Book(Kind kind, int copies) { this.kind = kind; this.copies = copies; }
    }

    public boolean lend(Book book) {
        Supplier<Boolean> rare = () -> { return book.kind == Kind.RARE; };
        if (book.copies < 0) {
            throw new IllegalArgumentException();
        }
        if (book.copies == 0) return false;
        return (!rare.get() || book.copies > 1);
    }

    public void check(Book book) { lend(book); }
}
"""
        test = """package example;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

import org.junit.jupiter.api.Test;

class FooTest {
    private static Foo.Book plain(int copies) { return new Foo.Book(Foo.Kind.PLAIN, copies); }

    private static Foo.Book rare(int copies) { return new Foo.Book(Foo.Kind.RARE, copies); }

    @Test
    void lend() {
        BODY
    }
}
""".replace("BODY", body)
        with patch.dict(globals(), {"FOO": source}):
            methods = self.run_tool(recorded_combinations, test).methods
        return [
            line.split("：")[1]
            for item in check_combinations(None, methods, [])[1]
            for line in item["missing"]
        ]

    def test_state_seen_with_only_some_outcomes_is_reported(self) -> None:
        self.assertEqual(
            self.lending(
                """assertEquals(true, new Foo().lend(plain(2)));
        assertEquals(false, new Foo().lend(plain(0)));
        assertEquals(false, new Foo().lend(rare(0)));"""
            ),
            ["kind = RARE 時沒有出現過「回傳 true」"],
        )

    def test_contrast_differing_only_in_the_state_is_accepted(self) -> None:
        # 一般書只剩一本仍可借，所以不可能因為剩一本而得到 false；有只差種類的對照就夠了。
        # 識別碼是隨機的、時間是現在，仍要認得出其餘內容相同。
        self.assertEqual(
            self.lending(
                """assertEquals(true, new Foo().lend(plain(1)));
        try { Thread.sleep(1100); } catch (InterruptedException error) { throw new AssertionError(error); }
        assertEquals(false, new Foo().lend(rare(1)));
        assertEquals(true, new Foo().lend(rare(2)));"""
            ),
            [],
        )

    def test_exceptions_are_one_outcome_and_still_reach_the_test(self) -> None:
        self.assertEqual(
            self.lending(
                """assertEquals(true, new Foo().lend(plain(2)));
        assertEquals(true, new Foo().lend(rare(2)));
        assertThrows(IllegalArgumentException.class, () -> new Foo().lend(plain(-1)));"""
            ),
            ["kind = RARE 時沒有出現過「拋出例外」"],
        )

    def test_methods_whose_result_cannot_be_wrapped_are_still_checked(self) -> None:
        source = """package example;

public final class Foo {
    public byte code(boolean late) { return 1; }

    public int size(boolean late) { return 2; }
}
"""
        test = """package example;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Test;

class FooTest {
    @Test
    void code() {
        assertEquals(1, new Foo().code(true));
        assertEquals(2, new Foo().size(true));
    }
}
"""
        with patch.dict(globals(), {"FOO": source}):
            methods = self.run_tool(recorded_combinations, test).methods
        # 只略過無法編譯的那一個方法。
        self.assertIsNone(methods[0]["calls"])
        self.assertEqual(methods[1]["calls"][0]["outcome"], "正常回傳")
        self.assertEqual(methods[0]["observed"], [["true"]])

    def test_reading_states_never_makes_validation_fail(self) -> None:
        source = """package example;

public final class Foo {
    public static int reads;

    public boolean isReady() { reads++; return true; }

    public int size(String text) { return text.length(); }
}
"""
        test = """package example;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Test;

class FooTest {
    @Test
    void size() {
        assertEquals(1, new Foo().size("a"));
        assertEquals(0, Foo.reads);
    }
}
"""
        with patch.dict(globals(), {"FOO": source}):
            methods = self.run_tool(recorded_combinations, test).methods
        self.assertEqual({str(method["states"]) for method in methods}, {"None"})

    def test_null_checks_are_ignored_but_the_rest_of_the_line_is_not(self) -> None:
        source = """package example;

import java.util.Objects;

public final class Foo {
    public int pick(String a, String b) {
        Objects.requireNonNull(b);
        return Objects.requireNonNull(a).length() + (Objects.equals(a, b) ? 1 : 0);
    }
}
"""
        test = """package example;

import org.junit.jupiter.api.Test;

class FooTest {
    @Test
    void runs() { new Foo().pick("a", "b"); }
}
"""
        with patch.dict(globals(), {"FOO": source}):
            survivors = self.mutate(test).survivors
        self.assertEqual({item["line"] for item in survivors}, {8})
        self.assertNotIn("requireNonNull", str([item["mutated"] for item in survivors]))
        self.assertIn("removed call to java/util/Objects::equals", str(survivors))

    def test_changes_without_a_wrong_result_are_not_reported(self) -> None:
        source = """package example;

public final class Foo {
    private static final Thread NONE = null;
    private static final Thread ONE = new Thread();
    private int size;

    public Foo(int size) { this.size = size; }

    public Thread none() { return NONE; }

    public Thread one() { return ONE; }

    @Override
    public int hashCode() { return size > 3 ? 31 * size : size; }
}
"""
        test = """package example;

import org.junit.jupiter.api.Test;

class FooTest {
    @Test
    void runs() { new Foo(5).none(); new Foo(1).one(); new Foo(1).hashCode(); }
}
"""
        with patch.dict(globals(), {"FOO": source}):
            survivors = self.mutate(test).survivors
        returned = [item["line"] for item in survivors if item["operator"] == "回傳值"]
        self.assertEqual(returned, [12])
        self.assertNotIn(15, {item["line"] for item in survivors})

    def test_enum_switch_table_is_reported_only_when_a_branch_changes(self) -> None:
        source = """package example;

public final class Foo {
    public int next(State state) {
        switch (state) {
            case NEW: return 10;
            case PAID: return 20;
            case SENT:
            case LOST: throw new IllegalStateException();
            default: return 0;
        }
    }
}

enum State { NEW, PAID, SENT, LOST }
"""
        test = """package example;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

import org.junit.jupiter.api.Test;

class FooTest {
    @Test
    void all() {
        assertEquals(10, new Foo().next(State.NEW));
        PAID
        assertThrows(IllegalStateException.class, () -> new Foo().next(State.SENT));
        assertThrows(IllegalStateException.class, () -> new Foo().next(State.LOST));
    }
}
"""
        paid = "assertEquals(20, new Foo().next(State.PAID));"
        with patch.dict(globals(), {"FOO": source}):
            complete = self.mutate(test.replace("PAID\n", f"{paid}\n", 1))
            missing = self.mutate(test.replace("        PAID\n", "", 1))
        # default 走不到，只有它的改法會留下。
        self.assertEqual([x for x in complete.survivors if x["line"] == 5], [])
        table = [x["mutated"] for x in missing.survivors if x["line"] == 5]
        self.assertEqual(table, ["RemoveSwitch 1 (case value 2)", "Substituted 2 with 3"])

    def test_unreadable_switches_are_never_treated_as_unchanged(self) -> None:
        name = "example/Foo$1.$SwitchMap$example$State:[I"
        use = (
            f"  0: getstatic     #1   // Field {name}\n  3: aload_1\n"
            "  4: invokevirtual #2   // Method example/State.ordinal:()I\n  7: iaload\n"
            "  8: tableswitch   { // 1 to 3\n     1: 36\n     2: 40\n     3: 40\n     default: 50\n  }\n"
        )
        before = "$SwitchMap$example$State=1,2,3"
        for after, bytecode, same in (
            (before, "", True),
            ("$SwitchMap$example$State=1,3,3", use, True),
            ("$SwitchMap$example$State=1,2,2", use + use.replace("3: 40", "3: 44"), False),
            ("$SwitchMap$example$State=2,2,3", use, False),
            ("$SwitchMap$example$State=1,2,4", use, False),
            ("$SwitchMap$example$State=1,3,3", use + f"getstatic #1 // Field {name}\n", False),
            ("failed", use, False),
        ):
            with self.subTest(after=after, bytecode=bytecode):
                self.assertEqual(same_switch_result(before, after, "example.Foo$1", bytecode), same)

    def test_array_size_is_mutated_only_when_written_in_the_source(self) -> None:
        source = """package example;

public final class Foo {
    public String text(int a, int b) {
        return String.format("%d-%d", a, b);
    }

    public int[] empty() {
        return new int[7];
    }
}
"""
        test = """package example;

import org.junit.jupiter.api.Test;

class FooTest {
    @Test
    void runs() { new Foo().text(1, 2); new Foo().empty(); }
}
"""
        with patch.dict(globals(), {"FOO": source}):
            survivors = self.mutate(test).survivors
        constants = {item["line"]: item["mutated"] for item in survivors if item["operator"] == "常數"}
        # 傳入 2 個可變參數，編譯器會建立大小為 2 的陣列。
        self.assertNotIn("Substituted 2 with 3", constants[5])
        self.assertEqual(constants[9], "Substituted 7 with 8")

    def test_rules_in_static_constants_are_checked_by_every_test(self) -> None:
        source = """package example;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.util.function.IntPredicate;

public interface Foo {
    IntPredicate LATE = days -> days > 10;
    BigDecimal RATE = new BigDecimal("1.005").setScale(2, RoundingMode.HALF_UP);
    int MAXIMUM = maximum();

    static int maximum() { return Integer.parseInt("3") + 1; }
}
"""
        test = """package example;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Test;

class FooTest {
    @Test
    void late() {
        assertEquals(true, Foo.LATE.test(11));
        assertEquals(DAYS > 10, Foo.LATE.test(DAYS));
    }

    @Test
    void constants() {
        assertEquals("1.01", Foo.RATE.toString());
        ASSERTION
    }
}
"""
        strong = "assertEquals(4, Foo.MAXIMUM);"
        with patch.dict(globals(), {"FOO": source}):
            result = self.mutate(test.replace("DAYS", "10").replace("ASSERTION", strong))
            self.assertEqual(result.survivors, [])
            self.assertGreater(result.summary["total"], 15)
            weak = self.mutate(test.replace("DAYS", "9").replace("ASSERTION", "")).survivors
        self.assertIn((8, "界線值"), {(item["line"], item["operator"]) for item in weak})
        self.assertIn((12, "算術運算"), {(item["line"], item["operator"]) for item in weak})
        self.assertNotIn(9, {item["line"] for item in weak})

    def test_skipped_code_never_passes(self) -> None:
        test = (
            FOO_TEST.replace("SAVED", '"save"').replace("FEE", "5.00").replace("RAW", "5").replace("EXTRA", "")
        )
        jacoco = """<report><package name="example"><class name="example/Foo">
          <method name="NAME" desc="()V"><counter type="BRANCH" missed="0" covered="2"/></method>
        </class></package></report>"""
        self.mutate(test, jacoco.replace("NAME", "fee"))
        with self.assertRaisesRegex(MutationError, "example.Foo.hidden"):
            self.mutate(test, jacoco.replace("NAME", "hidden"))
        with patch.dict(globals(), {"FOO": "package example;\n\npublic interface Foo { }\n"}):
            with self.assertRaisesRegex(MutationError, "找不到可以改壞的程式"):
                self.mutate("""package example;

class FooTest {
    @org.junit.jupiter.api.Test
    void nothing() { }
}
""")

    def test_every_argument_position_is_changed_separately(self) -> None:
        source = """package example;

public final class Foo {
    public interface Port {
        void send(long id, String name, double rate, boolean urgent, int[] codes, char kind);
    }

    public void run(Port port, long id, String name, double rate) {
        port.send(id, name, rate, false, new int[0], 'A');
    }
}
"""
        test = """package example;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Test;

class FooTest {
    @Test
    void sends() {
        StringBuilder seen = new StringBuilder();
        new Foo().run((id, name, rate, urgent, codes, kind) -> seen.append(CHECKED), 7L, "n", 0.5);
        assertEquals("EXPECTED", seen.toString());
    }
}
"""
        everything = 'id + name + rate + urgent + codes.length + kind'
        for checked, expected, missed in (
            (everything, "7n0.5false0A", []),
            ('name', "n", [1, 3, 4, 5, 6]),
        ):
            with self.subTest(checked=checked), patch.dict(globals(), {"FOO": source}):
                survivors = self.mutate(
                    test.replace("CHECKED", checked).replace("EXPECTED", expected)
                ).survivors
                arguments = [x["mutated"] for x in survivors if x["operator"] == "傳入參數"]
                effects = {
                    1: "by adding 1", 2: "by appending # (null becomes null#)", 3: "by adding 1",
                    4: "by negating it", 5: "to null", 6: "by adding 1",
                }
                self.assertEqual(
                    arguments,
                    ["；".join(f"changed argument {n} of call to example/Foo$Port::send {effects[n]}" for n in missed)]
                    if missed else [],
                )

    def test_every_pit_rule_has_a_name_and_a_hint(self) -> None:
        self.assertEqual(set(OPERATORS.values()), set(HINTS))
        for version in (PIT_VERSION, JAVA_8_PIT_VERSION):
            jar = Path.home() / f".m2/repository/org/pitest/pitest/{version}/pitest-{version}.jar"
            if version == JAVA_8_PIT_VERSION and not jar.is_file():
                # 只有跑過 Java 8 專案才會下載；兩版的規則由 CI 的 Java 8 工作實際執行。
                continue
            with zipfile.ZipFile(jar) as archive:
                services = archive.read(
                    "META-INF/services/org.pitest.mutationtest.engine.gregor.MethodMutatorFactory"
                ).decode()
            names = {
                line.rsplit(".", 1)[-1] for line in services.splitlines() if not line.startswith("#")
            }
            self.assertEqual(names - {"ConstructorCallMutator"} - set(OPERATORS), set())

    def test_unsupported_test_framework_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write(
                root / "target/surefire-reports/r.xml",
                '<testsuite><properties><property name="java.home" value="/jdk"/>'
                '<property name="surefire.test.class.path" value="/m2/testng-7.10.2.jar"/></properties></testsuite>',
            )
            with self.assertRaisesRegex(RequestError, "只支援 JUnit 4"):
                maven_test_environment(root, "r.xml")


if __name__ == "__main__":
    unittest.main()
