"""只刪另一個測試完全能取代的測試；看不出來的一律留下。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from prune_unit_tests import confirmed
from unit_test_mutation import Mutation
from unit_test_redundancy import (
    Evidence,
    collect,
    culprits,
    redundant,
    remove_tests,
    candidate_methods as methods_in,
    method_name as name_of,
)
from validate_unit_test import RequestError


@pytest.mark.parametrize(
    ("unit", "name"),
    [
        ("a.FooTest.[engine:junit-jupiter]/[class:a.FooTest]/[method:pays(int)]", "#pays"),
        ("[engine:junit-jupiter]/[class:a.FooTest]/[nested-class:Late]/[nested-class:Vip]/[method:pays()]", "$Late$Vip#pays"),
        ("[engine:junit-jupiter]/[class:a.FooTest]/[test-template:pays(int)]/[test-template-invocation:#2]", "#pays"),
        ("[engine:junit-vintage]/[runner:a.FooTest]/[test:pays(a.FooTest)]", "#pays"),
        ("a.FooTest.pays(a.FooTest)", "#pays"),
        ("a.FooTest.pays[0: x](a.FooTest)", "#pays"),
    ],
)
def test_every_form_of_a_test_name_is_read(unit: str, name: str) -> None:
    assert name_of(unit) == name


def find(killed: dict[str, str], inputs: dict[str, str]) -> dict[str, str]:
    evidence = Evidence(
        {test: set(value) for test, value in killed.items()}, {}, {test: set(value) for test, value in inputs.items()}
    )
    return redundant(list(killed), set(killed), evidence)


def test_same_faults_with_other_inputs_are_kept() -> None:
    """突變測試不會多加條件；只看它會刪掉唯一用過這種輸入的測試。"""
    assert find({"a": "12", "b": "1"}, {"a": "x", "b": "y"}) == {}
    assert find({"a": "12", "b": "1"}, {"a": "xy", "b": "y"}) == {"b": "a"}


def test_one_test_must_replace_everything() -> None:
    assert find({"a": "1", "b": "2", "c": "12"}, {"a": "x", "b": "y", "c": "xy"}) == {"a": "c", "b": "c"}
    assert find({"a": "1", "b": "2", "c": "12"}, {"a": "x", "b": "x", "c": "z"}) == {}


def test_of_two_equal_tests_the_first_one_stays() -> None:
    assert find({"a": "1", "b": "1", "c": "1"}, {"a": "x", "b": "x", "c": "x"}) == {"b": "a", "c": "a"}


def test_tests_that_never_call_the_target_are_kept() -> None:
    assert find({"a": "1", "b": ""}, {"a": "x"}) == {}


def mutation(line: int, status: str, method: str = "pay", **changes: tuple[str, ...]) -> Mutation:
    return Mutation(line, "常數", "x", "a.Foo", method, status, ("1", "m"), **changes)


def test_unclear_detections_count_for_every_test_that_ran_them() -> None:
    evidence = collect(
        [
            mutation(1, "KILLED", killing=("a.T.a(a.T)",), covering=("a.T.a(a.T)", "a.T.b(a.T)")),
            mutation(2, "TIMED_OUT", covering=("a.T.b(a.T)",)),
            mutation(3, "SURVIVED", covering=("a.T.a(a.T)",)),
            # 只在第一個測試執行，不能證明是它抓到的。
            mutation(4, "KILLED", "<clinit>", killing=("a.T.a(a.T)",)),
        ],
        [["0", "#a", "x"]],
    )
    assert {test: len(faults) for test, faults in evidence.killed.items()} == {"#a": 1, "#b": 1}
    assert len(evidence.killers) == 3
    assert evidence.inputs == {"#a": {"0 x"}}


def test_lost_faults_bring_back_the_tests_that_caught_them() -> None:
    before = {"1": {"a", "b"}, "2": {"b"}, "3": {"kept"}}
    assert culprits(before, before, {"a", "b"}) == set()
    assert culprits(before, {"1": set(), "3": set()}, {"a", "b"}) == {"b"}
    # 找不到是誰造成的，全部放回。
    assert culprits(before, {"1": set(), "2": set()}, {"a", "b"}) == {"a", "b"}


SOURCE = """package a;

import java.util.List;
import java.util.Set;

class FooTest {
    private int field; // 欄位的說明

    // 推測：舊標記
    /** 說明 */
    @Test
    void drop() {
        check(List.of(1));
    }

    @ParameterizedTest
    @MethodSource("rows")
    void dropRows(int row) {
    }

    static Set<Integer> rows() {
        return Set.of(1);
    }

    private void check(Object value) {
    }

    @Nested
    class Late {
        @Test
        void drop() {
        }

        @Test
        void keep() {
        }
    }

    @Test
    void twice() {
    }

    @Test
    void twice(TestInfo info) {
    }
}
"""


def test_removal_takes_comments_and_what_nobody_uses_any_more() -> None:
    content = remove_tests(SOURCE.encode(), {"#drop", "#dropRows"}, set()).decode()
    assert content.startswith("package a;\n\nclass FooTest {\n    private int field; // 欄位的說明\n\n    @Nested\n")
    assert content.endswith(SOURCE[SOURCE.index("    @Nested") :])


def test_removal_inside_a_nested_class() -> None:
    content = remove_tests(SOURCE.encode(), {"$Late#drop"}, set()).decode()
    assert "class Late {\n        @Test\n        void keep() {" in content
    assert "void drop() {\n        check" in content


def test_static_methods_used_by_other_test_files_stay() -> None:
    assert "rows()" in remove_tests(SOURCE.encode(), {"#dropRows"}, {"rows"}).decode()


def test_windows_line_endings_are_kept() -> None:
    windows = SOURCE.replace("\n", "\r\n").encode()
    expected = remove_tests(SOURCE.encode(), {"#drop"}, set()).replace(b"\n", b"\r\n")
    assert remove_tests(windows, {"#drop"}, set()) == expected


def test_methods_with_the_same_name_are_not_candidates() -> None:
    assert [item.name for item in methods_in(SOURCE.encode())] == ["#drop", "#dropRows", "$Late#drop", "$Late#keep"]


def test_every_candidate_needs_exactly_one_decision() -> None:
    record = {"candidates": [{"test": "#a", "kept": "#c"}, {"test": "#b", "kept": "#c"}]}
    yes = {"remove": True, "rule": "r", "reason": "x"}
    for decisions in ([], [{"test": "#a", **yes}], [{"test": "#a", **yes}, {"test": "#z", **yes}]):
        with pytest.raises(RequestError):
            confirmed(record, decisions)
    chosen = confirmed(record, [{"test": "#a", **yes}, {"test": "#b", **yes, "remove": False}])
    assert list(chosen) == ["#a"]
