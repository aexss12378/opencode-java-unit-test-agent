from __future__ import annotations

import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPOSITORY = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY / ".opencode/tools"))

from check_unit_test_pull_request import check_pull_request
from unit_test_survivors import COMMIT_KEY, commit_lines, split_confirmed
from validate_unit_test import RequestError

TEST_PATH = "src/test/java/example/FooTest.java"


class CheckPullRequestTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name)
        self.git("init", "-q")
        self.write("src/main/java/example/Foo.java", "class Foo {}")
        self.write("src/test/java/example/OldTest.java", "class OldTest {}")
        self.commit()
        self.git("branch", "base")

    def git(self, *arguments: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
             "-c", "commit.gpgSign=false", *arguments],
            cwd=self.repo, check=True, capture_output=True,
        )

    def write(self, path: str, content: str) -> None:
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")

    def commit(self, message: str = "change") -> None:
        self.git("add", "--all")
        self.git("commit", "-qm", message)

    def check(self, result: dict[str, object] | None = None) -> tuple[bool, str, object]:
        output = io.StringIO()
        with (
            patch(
                "check_unit_test_pull_request.validate",
                return_value=result or {"status": "validation-passed", "message": ""},
            ) as validate,
            contextlib.redirect_stdout(output),
        ):
            passed = check_pull_request(self.repo, "base")
        return passed, output.getvalue(), validate

    def test_only_changed_tests_are_validated_with_their_case_ids(self) -> None:
        self.write(TEST_PATH, "class FooTest { /* UT-002 UT-001 UT-001 */ }")
        self.commit()
        passed, _, validate = self.check()
        self.assertTrue(passed)
        validate.assert_called_once()
        target, data = validate.call_args.args
        self.assertEqual((target.target_class, target.test_file), ("example.Foo", TEST_PATH))
        self.assertEqual([case["id"] for case in data["test_cases"]], ["UT-001", "UT-002"])

    def test_failure_lists_rule_line_and_fix(self) -> None:
        self.write(TEST_PATH, "class FooTest { /* UT-001 */ }")
        self.commit()
        violation = {"rule": "ThreadSleep", "lines": [3, 9], "fix": "修法"}
        passed, output, _ = self.check(
            {"status": "lint-failed", "message": "違反規則", "lint_violations": [violation]}
        )
        self.assertFalse(passed)
        self.assertIn(f"{TEST_PATH}:3 ThreadSleep：修法", output)
        self.assertIn(f"{TEST_PATH}:9 ThreadSleep：修法", output)

    def test_missing_combinations_are_shown_but_do_not_fail(self) -> None:
        self.write(TEST_PATH, "class FooTest { /* UT-001 */ }")
        self.commit()
        missing = {"name": "move(State, Event)", "total": 4, "missing_count": 1, "missing": ["A × X"]}
        passed, output, validate = self.check(
            {
                "status": "validation-passed",
                "message": "",
                "validation": {"java": {"jdk_version": 17}, "combinations": {"missing": [missing]}},
            }
        )
        self.assertTrue(passed)
        self.assertIn("move(State, Event) 共 4 組，有 1 組沒測：A × X", output)
        self.assertFalse(validate.call_args.args[1]["combinations_required"])

    def test_only_survivors_confirmed_in_the_commit_are_accepted(self) -> None:
        survivor = {"id": "M-01", "line": 3, "operator": "條件", "original": "a < b", "mutated": "a <= b", "hint": "h"}
        result = {"status": "mutation-survived", "message": "", "mutation_survivors": [survivor]}
        self.write(TEST_PATH, "class FooTest { /* UT-001 */ }")
        self.commit()
        self.assertFalse(self.check(result)[0])

        self.write(TEST_PATH, "class FooTest { /* UT-001 確認過 */ }")
        self.commit("\n".join(["test", "", *commit_lines([{**survivor, "verdict": "no-effect"}])]))
        passed, output, _ = self.check(result)
        self.assertTrue(passed)
        self.assertIn("第 3 行 a < b → a <= b 沒抓到", output)

        # 正式程式改過行號，或同一行多出一個，都要重新確認。
        for survivors in ([{**survivor, "line": 4}], [survivor, {**survivor, "id": "M-02"}]):
            passed, output, _ = self.check({**result, "mutation_survivors": survivors})
            self.assertFalse(passed)
            self.assertIn("也沒有確認紀錄", output)

    def test_unreadable_or_rejected_confirmations_do_not_count(self) -> None:
        survivor = {"line": 3, "operator": "條件", "original": "a", "mutated": "b"}
        for line in (
            *commit_lines([{**survivor, "verdict": "rejected"}]),
            f"{COMMIT_KEY}[]",
            f"{COMMIT_KEY}not json",
        ):
            with self.subTest(line=line):
                self.assertEqual(split_confirmed([survivor], line), ([], [survivor]))

    def test_test_without_case_ids_fails(self) -> None:
        self.write(TEST_PATH, "class FooTest {}")
        self.commit()
        passed, output, validate = self.check()
        self.assertFalse(passed)
        self.assertIn("test-cases-missing", output)
        validate.assert_not_called()

    def test_any_other_change_fails_without_running_code(self) -> None:
        for path in (
            "src/main/java/example/Foo.java",
            "pom.xml",
            ".opencode/tools/lint/ruleset.xml",
            "src/test/java/example/MissingTest.java",
            "src/test/java/example/Helper.java",
            "src/test/resources/FooTest.java",
        ):
            with self.subTest(path=path):
                self.git("reset", "-q", "--hard", "base")
                self.write(TEST_PATH, "class FooTest { /* UT-001 */ }")
                self.write(path, "changed")
                self.commit()
                passed, output, validate = self.check()
                self.assertFalse(passed)
                self.assertIn(path, output)
                validate.assert_not_called()

    def test_deleting_a_test_fails(self) -> None:
        (self.repo / "src/test/java/example/OldTest.java").unlink()
        self.commit()
        self.assertFalse(self.check()[0])

    def test_empty_or_unknown_comparison_is_an_error(self) -> None:
        with self.assertRaisesRegex(RequestError, "沒有任何變更"):
            self.check()
        with self.assertRaisesRegex(RequestError, "無法比對"):
            check_pull_request(self.repo, "missing")


class TemplateTest(unittest.TestCase):
    def test_this_repository_uses_the_published_template(self) -> None:
        """這個 repo 由 tests.yml 呼叫範本，失敗時「全部檢查通過」才會跟著失敗。"""
        template = (REPOSITORY / ".opencode/ci/github.yml").read_text(encoding="utf-8")
        self.assertEqual(
            (REPOSITORY / ".github/workflows/unit-test-check.yml").read_text(encoding="utf-8"),
            template.replace("\n  pull_request:\n", "\n  workflow_call:\n"),
        )
        self.assertIn(
            "uses: ./.github/workflows/unit-test-check.yml",
            (REPOSITORY / ".github/workflows/tests.yml").read_text(encoding="utf-8"),
        )


if __name__ == "__main__":
    unittest.main()
