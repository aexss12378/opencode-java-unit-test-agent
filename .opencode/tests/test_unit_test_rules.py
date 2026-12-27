from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from unit_test_rules import check_combinations, described_issues, expected_changes

STATUS = "example.Status"
EVENT = "example.Event"
CONSTANTS = {STATUS: ["OPEN", "CLOSED"], EVENT: ["PAY", "SHIP", "STOP"], "boolean": ["false", "true"]}


def method(types: list[str], *observed: list[str]) -> dict[str, Any]:
    return {
        "method": "next",
        "line": 1,
        "parameters": [f"p{index}" for index in range(len(types))],
        "types": types,
        "constants": [CONSTANTS[name] for name in types],
        "observed": list(observed),
    }


def brief(*combinations: str) -> dict[str, Any]:
    return {
        "rules": [
            {"id": "R-01", "rule": "r", "source": "docs/a.md:1", "basis": "spec", "combinations": list(combinations)}
        ]
    }


class CombinationTest(unittest.TestCase):
    def test_without_a_brief_every_combination_is_required(self) -> None:
        record, missing = check_combinations(
            None, [method([STATUS, EVENT], ["OPEN", "PAY"], ["OPEN", "SHIP"]), method([STATUS])], []
        )
        self.assertEqual(
            missing,
            [
                {
                    "rule_id": "C-01",
                    "name": "next(p0, p1)",
                    "total": 6,
                    "missing_count": 4,
                    "missing": ["OPEN × STOP", "CLOSED × PAY、SHIP、STOP"],
                }
            ],
        )
        self.assertEqual(record["checked"][0]["covered"], 2)

    def test_brief_decides_which_parameters_matter(self) -> None:
        observed = [[status, "true", event] for status in CONSTANTS[STATUS] for event in CONSTANTS[EVENT]]
        methods = [method([STATUS, "boolean", EVENT], *observed)]
        record, missing = check_combinations(brief(EVENT, STATUS), methods, [])
        self.assertEqual(missing, [])
        self.assertEqual(
            record["checked"], [{"rule_id": "R-01", "name": "Event × Status", "total": 6, "covered": 6}]
        )

    def test_same_type_twice_uses_both_parameters(self) -> None:
        methods = [method([STATUS, STATUS], ["OPEN", "CLOSED"])]
        _, missing = check_combinations(brief(STATUS, STATUS), methods, [])
        self.assertEqual(missing[0]["missing"], ["OPEN × OPEN", "CLOSED × OPEN、CLOSED"])

    def test_explained_combinations_are_recorded_but_do_not_block(self) -> None:
        issue = {"rule_id": "C-01", "kind": "cannot-test", "reason": "x"}
        record, missing = check_combinations(None, [method([STATUS, EVENT])], [issue])
        self.assertEqual(missing, [])
        self.assertEqual((record["checked"][0]["covered"], record["checked"][0]["total"]), (0, 6))

    def test_combinations_that_cannot_be_observed_are_disclosed(self) -> None:
        record, missing = check_combinations(brief(STATUS, EVENT), [method([STATUS])], [])
        self.assertEqual(missing, [])
        self.assertEqual(record["unchecked"][0]["rule_id"], "R-01")

        huge = method([STATUS] * 8)
        record, missing = check_combinations(None, [huge], [])
        self.assertEqual(missing, [])
        self.assertIn("256", record["unchecked"][0]["reason"])


class StateTest(unittest.TestCase):
    def methods(self, *values: str) -> list[dict[str, Any]]:
        states = [
            {"object": "book", "property": "info.kind", "value": value, "constants": ["PLAIN", "RARE"]}
            for value in values
        ]
        return [{**method([]), "objects": ["note", "book"], "states": states}]

    def test_every_value_must_be_seen(self) -> None:
        record, missing = check_combinations(None, self.methods("PLAIN"), [])
        self.assertEqual(
            missing,
            [
                {
                    "name": "next 的 book",
                    "total": 2,
                    "missing_count": 1,
                    "missing": [f"{self.first_id(missing)}：info.kind = RARE"],
                }
            ],
        )
        self.assertEqual(record["checked"][0]["covered"], 1)
        self.assertEqual(check_combinations(None, self.methods("PLAIN", "RARE"), [])[1], [])

    @staticmethod
    def first_id(missing: list[Any]) -> str:
        return str(missing[0]["missing"][0].split("：")[0])

    def test_reason_releases_only_the_item_it_names(self) -> None:
        value = self.methods("PLAIN")
        value[0]["states"][0]["constants"] = ["PLAIN", "RARE", "LOST"]
        _, missing = check_combinations(None, value, [])
        first = self.first_id(missing)
        self.assertRegex(first, r"^S-[0-9]{8}$")
        issue = {"rule_id": first, "kind": "cannot-test", "reason": "x"}
        record, rest = check_combinations(None, value, [issue])
        self.assertEqual([line.split("：")[1] for line in rest[0]["missing"]], ["info.kind = LOST"])
        [described] = described_issues(None, {"rule_issues": [issue]}, record)
        self.assertEqual(described["rule"], "next 的 book：info.kind = RARE")
        # 整個物件的編號不能一次放行全部。
        whole = {**issue, "rule_id": "S-02"}
        self.assertEqual(check_combinations(None, value, [whole])[1], missing)

    def test_reason_is_dropped_once_the_state_is_tested(self) -> None:
        _, missing = check_combinations(None, self.methods("PLAIN"), [])
        issue = {"rule_id": self.first_id(missing), "kind": "cannot-test", "reason": "x"}
        record, _ = check_combinations(None, self.methods("PLAIN", "RARE"), [issue])
        self.assertEqual(described_issues(None, {"rule_issues": [issue]}, record), [])

    def test_methods_without_recorded_results_are_disclosed(self) -> None:
        value = [{**self.methods("PLAIN", "RARE")[0], "calls": None}]
        record, missing = check_combinations(None, value, [])
        self.assertEqual(missing, [])
        self.assertIn("第 1 行 next", record["unchecked"][0]["name"])

    def test_single_parameter_is_checked_but_combined_ones_are_not_repeated(self) -> None:
        state = {"object": "p0", "property": "", "value": "OPEN", "constants": CONSTANTS[STATUS]}
        single = {**method([STATUS], ["OPEN"]), "objects": ["p0"], "states": [state]}
        _, missing = check_combinations(None, [single], [])
        self.assertEqual([line.split("：")[1] for line in missing[0]["missing"]], ["CLOSED"])
        both = {**method([STATUS, EVENT]), "objects": ["p0", "p1"], "states": [state]}
        _, missing = check_combinations(None, [both], [])
        self.assertEqual([item["rule_id"] for item in missing], ["C-01"])

    def lending(self, *calls: tuple[str, str, str]) -> list[str]:
        """每次呼叫是（結果、書的種類、其餘內容）。"""
        value = self.methods("PLAIN", "RARE")[0]
        value["calls"] = [
            {
                "outcome": outcome,
                "states": [["book", "info.kind", kind], ["book", "isRare()", str(kind == "RARE")]],
                "details": ["book.info.kind", kind, "book.copies", copies],
            }
            for outcome, kind, copies in calls
        ]
        return [
            line.split("：")[1]
            for item in check_combinations(None, [value], [])[1]
            for line in item["missing"]
        ]

    def test_every_state_must_be_seen_with_every_outcome(self) -> None:
        no, yes = ("no", "PLAIN", "0"), ("yes", "PLAIN", "1")
        # 兩個一起變動的狀態只列一次。
        self.assertEqual(self.lending(no, yes, ("no", "RARE", "0")), ["info.kind = RARE 時沒有出現過「yes」"])
        self.assertEqual(self.lending(no, yes, ("no", "RARE", "0"), ("yes", "RARE", "5")), [])

    def test_impossible_outcome_is_waived_only_by_an_exact_contrast(self) -> None:
        calls = [("no", "PLAIN", "0"), ("yes", "PLAIN", "1"), ("no", "RARE", "0")]
        self.assertEqual(self.lending(*calls, ("no", "RARE", "1")), [])
        self.assertNotEqual(self.lending(*calls, ("no", "RARE", "2")), [])

    def test_states_of_different_objects_changing_together_are_both_reported(self) -> None:
        value = self.methods("PLAIN", "RARE")[0]
        value["states"].append({"object": "note", "property": "late", "value": "true", "constants": ["true"]})
        value["calls"] = [
            {
                "outcome": outcome,
                "states": [["book", "info.kind", kind], ["note", "late", late]],
                "details": ["book.info.kind", kind, "note.late", late, "note.size", size],
            }
            for outcome, kind, late, size in (("no", "PLAIN", "false", "0"), ("yes", "PLAIN", "false", "1"), ("no", "RARE", "true", "0"))
        ]
        missing = check_combinations(None, [value], [])[1]
        self.assertEqual([item["name"] for item in missing], ["next 的 note", "next 的 book"])

    def test_unreadable_states_are_disclosed(self) -> None:
        record, missing = check_combinations(None, [{**method([]), "objects": ["book"], "states": None}], [])
        self.assertEqual(missing, [])
        self.assertEqual(record["unchecked"][0]["name"], "物件狀態與各狀態的結果")


class ExpectedChangeTest(unittest.TestCase):
    def test_only_changes_after_a_failed_test_are_reported(self) -> None:
        def attempt(status: str, expected: str) -> dict[str, Any]:
            return {"status": status, "expected": {"UT-001": expected}}

        self.assertEqual(expected_changes([attempt("maven-failed", "1"), attempt("test-failed", "2")]), [])
        self.assertEqual(
            expected_changes([attempt("test-failed", "1"), attempt("test-failed", "2"), attempt("x", "1")]), []
        )
        self.assertEqual(
            expected_changes([attempt("test-failed", "1"), attempt("x", "2")]),
            [{"id": "UT-001", "before": "1", "after": "2"}],
        )


if __name__ == "__main__":
    unittest.main()
