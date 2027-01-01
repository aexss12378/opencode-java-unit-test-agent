"""沒有規格時找可疑處的測試。SpotBugs 的部分需要 JDK，並由 Maven 下載工具。"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

REPOSITORY = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY / ".opencode/tools"))

from unit_test_brief import brief_batch, build_brief
from unit_test_pr_body import ClassReport, pull_request_body
from unit_test_records import Brief
from unit_test_suspicions import analyze, unexpected_crashes
from validate_unit_test import child_environment, run_command

LOAN = """package shop;

/** 一次最多借
 * 10 本書。 */
public class Loan {
    boolean borrow(int count) { return count <= 10; }

    boolean renew(int count) { return count < 10; }

    String name(String value) {
        return value.trim();
    }

    String checked(String value) {
        if (value == null) throw new NullPointerException("value");
        return value;
    }

    NullPointerException failure() {
        return new NullPointerException();
    }
}
"""
SOURCE = "src/main/java/shop/Loan.java"
TEST = "src/test/java/shop/LoanTest.java"


def write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def quote(text: str, path: str = SOURCE) -> dict[str, str]:
    return {"path": path, "text": text}


def suspicion(*quotes: dict[str, str], kind: str = "inconsistent") -> dict[str, Any]:
    return {"kind": kind, "example": "剛好 10 本時，借書允許、續借拒絕", "quotes": list(quotes)}


class ProjectTest(unittest.TestCase):
    maxDiff = None

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name).resolve()
        write(self.repo / "pom.xml", "<project/>")
        write(self.repo / SOURCE, LOAN)
        write(self.repo / "src/main/java/shop/Other.java", "package shop;\nclass Other { int limit = 5; int size; }\n")
        write(self.repo / TEST, "class LoanTest {}\n")

    def brief(self, item: dict[str, Any] | None, source: str = f"{SOURCE}#borrow") -> tuple[Brief, list[str]]:
        rule = {"rule": "剛好 10 本可以借", "source": source, "suspicion": item}
        return build_brief(
            self.repo,
            "shop.Loan",
            {"specs": [], "rules": [rule], "unclear": []},
            lambda path: path.startswith("docs/"),
            lambda _repo, _location: None,
        )


class BriefSuspicionTest(ProjectTest):
    def test_quotes_are_located_by_the_tool(self) -> None:
        brief, problems = self.brief(
            suspicion(quote("一次最多借 10 本書"), quote("return count <  10;"), kind="contradicts-text")
        )
        self.assertEqual(problems, [])
        found = brief["rules"][0]["suspicion"]
        assert found
        self.assertEqual(
            found["quotes"],
            [
                {"location": f"{SOURCE}:3", "text": "一次最多借 10 本書"},
                {"location": f"{SOURCE}:8", "text": "return count < 10;"},
            ],
        )
        # 子代理不需要知道，否則可能改寫預期結果。
        self.assertNotIn("suspicion", brief_batch(brief, 1)["rules"][0])

    def test_unverifiable_evidence_is_rejected(self) -> None:
        other = "src/main/java/shop/Other.java"
        for item, message in (
            (suspicion(quote("count <= 10"), quote("count <= 5")), "不在檔案裡"),
            (suspicion(quote("count <= 10"), quote("count")), "請多引用一些"),
            (suspicion(quote("count <= 10"), quote("return count <= 10;")), "重疊"),
            (suspicion(quote("limit = 5", other), quote("int size", other)), "受測類別自己"),
            (suspicion(quote("count <= 10"), quote("x", "../Foo.java")), "檔案不存在"),
            (suspicion(quote("count <= 10"), quote("x", TEST)), "檔案不存在"),
        ):
            with self.subTest(message=message):
                self.assertIn(message, "".join(self.brief(item)[1]))

    def test_rules_with_a_specification_are_not_suspicious(self) -> None:
        item = suspicion(quote("count <= 10"), quote("count < 10"))
        self.assertIn("規格沒寫的規則", "".join(self.brief(item, "docs/rules.md:1")[1]))


class CrashTest(ProjectTest):
    def crashes(self, *records: tuple[int, str, str], name: str = "NullPointerException") -> list[Any]:
        rows = [[name, "shop.Loan", str(line), origin, method] for line, origin, method in records]
        return list(unexpected_crashes(self.repo, TEST, rows))

    def test_one_line_is_reported_once(self) -> None:
        self.assertEqual(
            self.crashes((11, "project", "first"), (11, "project", "second"), (11, "project", "first")),
            [
                {
                    "exception": "NullPointerException",
                    "location": f"{SOURCE}:11",
                    "code": "return value.trim();",
                    "tests": ["first", "second"],
                }
            ],
        )

    def test_deliberate_exceptions_are_not_crashes(self) -> None:
        self.assertEqual(self.crashes((15, "project", "a"), (20, "project", "b"), (999, "project", "c")), [])
        for stub in (
            "when(x.y()).thenThrow(new NullPointerException());",
            "doThrow(NullPointerException.class).when(x).y();",
            "throw new NullPointerException();",
        ):
            write(self.repo / TEST, stub)
            self.assertEqual(self.crashes((11, "project", "a")), [], stub)
        write(self.repo / TEST, "assertThrows(NullPointerException.class, () -> loan.name(null));")
        self.assertEqual(len(self.crashes((11, "project", "a"))), 1)


class PullRequestTest(ProjectTest):
    def report(self, **submission: Any) -> ClassReport:
        brief, problems = self.brief(suspicion(quote("count <= 10"), quote("count < 10")))
        self.assertEqual(problems, [])
        crash = {"exception": "NullPointerException", "location": f"{SOURCE}:11", "code": "return value.trim();", "tests": ["nullName"]}
        validation: Any = {
            "status": "validation-passed", "expected": {}, "rule_issues": [],
            "mutation": {"total": 9, "detected": 9, "survived": 0},
            "rule_tests": {"R-01": ["borrowsTen"]}, "crashes": [crash],
        }
        content: Any = {
            "outcome": "passed", "decisions": [], "rules": [], "assumptions": [], "untested": [],
            "static_analysis": {"findings": [], "problem": None}, **submission,
        }
        return ClassReport("shop.Loan", content, [validation], brief=brief)

    def test_evidence_is_listed_by_how_it_was_checked(self) -> None:
        finding = {"pattern": "NP_ALWAYS_NULL", "message": "Null pointer", "locations": [f"{SOURCE}:12"]}
        # 已列為實際跑到的例外，不重複列。
        repeated = {"pattern": "NP_OTHER", "message": "Repeated", "locations": [f"{SOURCE}:11"]}
        report = self.report(static_analysis={"findings": [finding, repeated], "problem": None})
        body = pull_request_body([report, report], [], {}, 4, None).split("## 2.")[0]
        self.assertTrue(body.startswith("## 1. 要你決定的事\n\n**程式可能有錯"), body)
        self.assertLess(body.index("確定會發生"), body.index("可能誤報"))
        self.assertLess(body.index("可能誤報"), body.index("AI 讀程式時發現的矛盾"))
        self.assertEqual(body.count("「return value.trim();」這一行會丟出 `NullPointerException`"), 1)
        self.assertEqual(body.count("NP_ALWAYS_NULL"), 1)
        self.assertNotIn("Repeated", body)
        self.assertEqual(body.count("剛好 10 本時，借書允許、續借拒絕"), 1)
        self.assertIn(f"`{SOURCE}:6`、`{SOURCE}:8`", body)
        self.assertIn("測試 `borrowsTen` 目前照程式的結果寫", body)
        self.assertEqual(report.suspect_tests, {"nullName", "borrowsTen"})

    def test_exception_required_by_the_specification_is_not_suspicious(self) -> None:
        report = self.report(rules=[{"rule": "空值要失敗", "spec": "docs/a.md:1", "tests": ["nullName"]}])
        self.assertEqual(report.crashes, [])
        self.assertEqual(report.suspect_tests, {"borrowsTen"})

    def test_missing_scan_is_disclosed(self) -> None:
        report = self.report(static_analysis={"findings": [], "problem": "下載失敗"})
        body = pull_request_body([report], [], {}, 4, None)
        self.assertIn("Loan：沒有用 SpotBugs 掃描（下載失敗）", body.split("## 5.")[1])

    def test_nothing_suspicious_adds_nothing(self) -> None:
        report = self.report()
        report.brief = None
        report.validations[0]["crashes"] = []
        self.assertNotIn("程式可能有錯", pull_request_body([report], [], {}, 4, None))


BUGS = """package shop;

import java.math.BigDecimal;

public class Loan {
    double rate(int part, int whole) { return part / whole; } // ICAST_IDIV_CAST_TO_DOUBLE

    BigDecimal total(BigDecimal value) {
        value.add(BigDecimal.ONE); // RV_RETURN_VALUE_IGNORED
        return value;
    }

    boolean same(Long first, Long second) { return first == second; } // RC_REF_COMPARISON

    boolean sameAgain(Long first, Long second) { return first != second; } // RC_REF_COMPARISON

    int step(int state) {
        int result = 0;
        switch (state) {
            case 1:
                result = 1;
            case 2:
                result = 2; // SF_DEAD_STORE_DUE_TO_SWITCH_FALLTHROUGH
                break;
            default:
                result = 3;
        }
        return result;
    }

    static class Inner {
        boolean matches(Integer id, String text) { return id.equals(text); } // EC_UNRELATED_TYPES
    }

    // 以下是寫法建議，不該回報。
    public byte[] shared = new byte[1];

    byte[] expose() { return shared; }

    double half(int value) { return value / 2.0; }

    boolean sameValue(Long first, Long second) { return first.equals(second); }
}
"""


@unittest.skipUnless(shutil.which("javac"), "需要 JDK")
class SpotBugsTest(ProjectTest):
    def scan(self, source: str) -> Any:
        write(self.repo / SOURCE, source)
        # 同一個模組的其他類別不列入。
        write(
            self.repo / "src/main/java/shop/Loans.java",
            "package shop;\nclass Loans { boolean same(Long a, Long b) { return a == b; } }\n",
        )
        classes = self.repo / "target/classes"
        classes.mkdir(parents=True)
        sources = sorted(str(path) for path in (self.repo / "src/main/java/shop").glob("Loan*.java"))
        subprocess.run(
            ["javac", "-g", "-encoding", "UTF-8", "-d", str(classes), *sources],
            check=True, capture_output=True,
        )
        shutil.copy2(REPOSITORY / "mvnw", self.repo / "mvnw")
        shutil.copytree(REPOSITORY / ".mvn", self.repo / ".mvn")
        java_home = Path(shutil.which("javac") or "").resolve().parents[1]
        classpath = os.pathsep.join([str(classes), str(self.repo / "missing.jar")])
        return analyze(
            self.repo, SOURCE, "shop.Loan", java_home, classpath, run_command, child_environment()
        )

    def test_only_likely_errors_in_the_target_are_reported(self) -> None:
        expected: dict[str, list[str]] = {}
        for number, line in enumerate(BUGS.splitlines(), start=1):
            _, mark, pattern = line.partition("; // " if "; // " in line else "} // ")
            if mark and pattern.isascii():
                expected.setdefault(pattern, []).append(f"{SOURCE}:{number}")
        result = self.scan(BUGS)
        self.assertIsNone(result["problem"])
        self.assertEqual({item["pattern"]: item["locations"] for item in result["findings"]}, expected)

    def test_failure_to_scan_is_explained(self) -> None:
        java_home = Path(shutil.which("javac") or "").resolve().parents[1]
        result = analyze(
            self.repo, SOURCE, "shop.Loan", java_home, "", run_command, child_environment()
        )
        self.assertEqual(result["findings"], [])
        self.assertIn("找不到編譯後的類別", result["problem"] or "")


if __name__ == "__main__":
    unittest.main()
