"""確認精簡後的回饋去掉雜訊，但保留真正的原因。"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

from unit_test_feedback import (
    MAXIMUM_FAILURES,
    MAXIMUM_ITEMS,
    FeedbackError,
    concise_failures,
    concise_maven_errors,
    concise_result,
    feedback_mode,
)

WORKTREE = Path("/repo/unit-test-worktrees/foo-1")
FOOTER = """[ERROR] -> [Help 1]
[ERROR] 
[ERROR] To see the full stack trace of the errors, re-run Maven with the -e switch.
[ERROR] Re-run Maven using the -X switch to enable full debug logging.
[ERROR] 
[ERROR] For more information about the errors and possible solutions, please read the following articles:
[ERROR] [Help 1] http://cwiki.apache.org/confluence/display/MAVEN/MojoFailureException"""


def failure(test: str, **values: object) -> dict[str, object]:
    return {
        "test_class": "example.FooTest",
        "test": test,
        "kind": "assertion-failure",
        "message": "expected: 1\n but was: 2",
        "test_source": f"example.FooTest.{test}(FooTest.java:1)",
        **values,
    }


class ConciseMavenErrorsTest(unittest.TestCase):
    def test_compile_errors_are_listed_once_with_their_details(self) -> None:
        raw = f"""[ERROR] COMPILATION ERROR : 
[ERROR] {WORKTREE}/src/FooTest.java:[33,13] cannot find symbol
[ERROR] {WORKTREE}/src/FooTest.java:[40,36] cannot find symbol
[ERROR] Failed to execute goal org.apache:x:testCompile (default) on project p: Compilation failure: Compilation failure: 
[ERROR] {WORKTREE}/src/FooTest.java:[33,13] cannot find symbol
[ERROR]   symbol:   class Servic
[ERROR]   location: class example.FooTest
[ERROR] {WORKTREE}/src/FooTest.java:[40,36] cannot find symbol
[ERROR]   symbol:   class BigDecima
[ERROR]   location: class example.FooTest
{FOOTER}"""
        self.assertEqual(
            concise_maven_errors(raw, WORKTREE),
            "src/FooTest.java:[33,13] cannot find symbol\n"
            "  symbol:   class Servic\n"
            "  location: class example.FooTest\n"
            "src/FooTest.java:[40,36] cannot find symbol\n"
            "  symbol:   class BigDecima\n"
            "  location: class example.FooTest",
        )

    def test_single_compile_error_on_the_goal_line_is_kept(self) -> None:
        raw = (
            "[ERROR] Failed to execute goal a:b:testCompile on project p: "
            f"Compilation failure -> [Help 1]\n{FOOTER}"
        )
        self.assertIn("Compilation failure", concise_maven_errors(raw, WORKTREE))

    def test_non_compile_cause_is_kept(self) -> None:
        raw = (
            "[ERROR] Failed to execute goal on project p: Could not resolve dependencies: "
            f"Could not find artifact example:missing:jar:1 -> [Help 1]\n{FOOTER}"
        )
        self.assertEqual(
            concise_maven_errors(raw, WORKTREE),
            "Failed to execute goal on project p: Could not resolve dependencies: "
            "Could not find artifact example:missing:jar:1",
        )

    def test_omitted_errors_are_counted(self) -> None:
        raw = "\n".join(f"[ERROR] {WORKTREE}/A.java:[{n},1] bad" for n in range(MAXIMUM_ITEMS + 3))
        self.assertTrue(concise_maven_errors(raw, WORKTREE).endswith("（另有 3 個錯誤未列出）"))


class ConciseFailuresTest(unittest.TestCase):
    def test_same_cause_is_merged_and_different_causes_are_kept(self) -> None:
        source = "example.Foo.run(Foo.java:9)"
        result = concise_failures(
            [
                failure("a", target_source=source),
                failure("b", target_source=source),
                failure("c"),
                failure("d"),
            ]
        )
        self.assertEqual([item["test"] for item in result["failures"]], ["a", "c", "d"])
        self.assertEqual(result["failures"][0]["same_cause_tests"], ["b"])

    def test_noise_is_removed_and_long_output_keeps_its_end(self) -> None:
        (item,) = concise_failures(
            [
                failure(
                    "a",
                    message="\nbut was:\n  X: boom\n\tat a.B.c(B.java:1)\n\t...(78 remaining lines not displayed)",
                    system_err="WARNING: A Java agent has been loaded dynamically (x.jar)\n",
                    system_out="start" + "x" * 5_000 + "real cause",
                )
            ]
        )["failures"]
        self.assertEqual(item["message"], "but was:\n  X: boom")
        self.assertNotIn("system_err", item)
        self.assertTrue(item["system_out"].endswith("real cause"))
        self.assertIn("省略前面", item["system_out"])
        self.assertLess(len(item["system_out"]), 600)

    def test_root_cause_is_kept(self) -> None:
        cause = {"exception": "java.lang.NullPointerException: key", "project_frames": ["example.A.b(A.java:1)"]}
        (item,) = concise_failures([failure("a", message=None, cause=cause)])["failures"]
        self.assertEqual(item["cause"], cause)

    def test_failed_static_initialization_suggests_loading_the_target_first(self) -> None:
        first = failure("a", exception="java.lang.ExceptionInInitializerError", message=None)
        later = failure("b", message="Could not initialize class example.Settings")
        for found in (first, later):
            with self.subTest(found=found):
                self.assertIn("載入順序", concise_failures([found])["hint"])
        self.assertNotIn("hint", concise_failures([failure("c")]))

    def test_omitted_causes_are_counted(self) -> None:
        result = concise_failures([failure(f"t{n}") for n in range(MAXIMUM_FAILURES + 2)])
        self.assertEqual(len(result["failures"]), MAXIMUM_FAILURES)
        self.assertEqual(result["omitted_causes"], 2)


class ConciseResultTest(unittest.TestCase):
    def test_only_actionable_fields_are_returned(self) -> None:
        survivors = [{"line": n, "original": "x" * 900, "hint": "h"} for n in range(12)]
        result = concise_result(
            {
                "status": "mutation-survived",
                "message": "m",
                "target_class": "example.Foo",
                "mutation_survivors": survivors,
                "validation": {
                    "java": {"jdk_version": 17},
                    "command": "mvn",
                    "coverage": {"passed": True, "percent": 100.0},
                    "mutation": {"total": 20, "detected": 8, "timed_out": 0, "survived": 12},
                },
                "attempts": {"used": 1, "maximum": 10, "remaining": 9},
            },
            WORKTREE,
        )
        self.assertEqual(
            set(result),
            {"status", "message", "mutation_survivors", "validation", "attempts"},
        )
        self.assertEqual(len(result["mutation_survivors"]), 12)
        self.assertLess(len(result["mutation_survivors"][0]["original"]), 230)
        self.assertEqual(result["validation"], {"mutation": {"total": 20, "survived": 12}})

    def test_repeated_lint_violations_are_counted(self) -> None:
        violations = [{"line": n} for n in range(MAXIMUM_ITEMS + 2)]
        result = concise_result(
            {"status": "s", "message": "m", "lint_violations": violations}, WORKTREE
        )
        self.assertEqual(len(result["lint_violations"]), MAXIMUM_ITEMS)
        self.assertEqual(result["omitted_lint_violations"], 2)

    def test_different_jdk_is_always_mentioned(self) -> None:
        def notes(java: dict[str, object]) -> object:
            result = {"status": "s", "message": "m", "validation": {"java": java}}
            return concise_result(result, WORKTREE).get("java_note")

        self.assertEqual(notes({"jdk_version": 21, "note": "n"}), "n")
        self.assertIsNone(notes({"jdk_version": 17}))

    def test_mode_defaults_to_concise_and_rejects_typos(self) -> None:
        for value, expected in (("", "concise"), ("full", "full")):
            with patch.dict(os.environ, {"UNIT_TEST_FEEDBACK": value}):
                self.assertEqual(feedback_mode(), expected)
        with patch.dict(os.environ, {"UNIT_TEST_FEEDBACK": "ful"}), self.assertRaises(FeedbackError):
            feedback_mode()


if __name__ == "__main__":
    unittest.main()
