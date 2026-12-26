"""確認排序依程式內容決定、略過的型別都有理由，而且不依賴類別名稱。"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("tree_sitter_java")

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / ".opencode/tools/rank_unit_test_targets.py"
SPEC = importlib.util.spec_from_file_location("rank_unit_test_targets", TOOL)
tool = importlib.util.module_from_spec(SPEC)
# dataclass 要從 sys.modules 找到模組，才能解析型別註記。
sys.modules[SPEC.name] = tool
SPEC.loader.exec_module(tool)

RULE = """
    public int apply(int age) {
        if (age < 18) {
            throw new IllegalArgumentException("too young");
        }
        return age * 2;
    }
"""


def git(repo: Path, *arguments: str) -> str:
    return subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            *arguments,
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def commit(repo: Path) -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", "change")


def write(repo: Path, name: str, code: str, *, test: bool = False) -> None:
    root = repo / ("src/test/java" if test else "src/main/java")
    path = root.joinpath(*name.split(".")).with_suffix(".java")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"package {name.rpartition('.')[0]};\n{code}", encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q", "-b", "main")
    write(tmp_path, "app.Rule", f"class Rule {{{RULE}}}")
    write(tmp_path, "app.Point", "record Point(int x, int y) {}")
    commit(tmp_path)
    return tmp_path


def names(result: dict) -> list[str]:
    return [target["target_class"] for target in result["selected"]]


def skipped(repo: Path) -> dict[str, str]:
    report = json.loads(
        (repo / ".git/opencode-unit-test-ranking.json").read_text("utf-8")
    )
    return {item["target_class"]: item["reason"] for item in report["skipped"]}


def score(repo: Path, name: str, code: str) -> float:
    write(repo, name, code)
    return next(t.score for t in tool.scan(repo) if t.name == name)


def test_score_depends_on_code_not_on_name(repo: Path) -> None:
    plain = score(repo, "app.Thing", f"class Thing {{{RULE}}}")
    service = score(
        repo, "app.service.ThingService", f"@Service class ThingService {{{RULE}}}"
    )
    entity = score(repo, "app.model.Order", f"@Entity class Order {{{RULE}}}")
    assert plain == service == entity > 0
    empty = "class EmptyService { String call(Gateway g) { return g.call(); } }"
    assert score(repo, "app.service.EmptyService", empty) == 0


def test_adapters_rank_after_the_same_rule_in_core_code(repo: Path) -> None:
    core = score(repo, "app.Core", f"class Core {{{RULE}}}")
    web = score(repo, "app.Web", f"@RestController class Web {{{RULE}}}")
    infra = score(repo, "app.infra.Fake", f"class Fake {{{RULE}}}")
    database = score(
        repo,
        "app.Store",
        f"import org.springframework.jdbc.core.JdbcTemplate;\nclass Store {{{RULE}}}",
    )
    assert core > web == infra > database > 0


def test_functional_style_rules_are_found(repo: Path) -> None:
    code = """interface Policy {
        Policy ADULT = age -> { if (age < 18) { return false; } return true; };
        boolean test(int age);
    }"""
    assert score(repo, "app.Policy", code) > 0
    match = "class M { Object f(Object o) { return Match(o).of(Case($(1), 1), Case($(), 2)); } }"
    assert score(repo, "app.M", match) == tool.WEIGHTS["判斷"]


@pytest.mark.parametrize(
    "body",
    [
        'String f(String a) { return "x" + a + "y"; }',
        "public boolean equals(Object o) { return o != null && o.hashCode() > 1; }",
        "int age; void setAge(int age) { this.age = age; }",
        'void f(java.util.List<String> a) { a.add("x"); }',
    ],
)
def test_boilerplate_does_not_count(repo: Path, body: str) -> None:
    assert score(repo, "app.Data", f"class Data {{ {body} }}") == 0


def test_null_checks_count_less_than_business_rules(repo: Path) -> None:
    template = "class %s { void f(Integer a) { if (%s) { throw new IllegalArgumentException(); } } }"
    null_check = score(repo, "app.A", template % ("A", "a == null"))
    rule = score(repo, "app.B", template % ("B", "a > 10"))
    mixed = score(repo, "app.C", template % ("C", "a == null || a > 10"))
    assert null_check == tool.WEIGHTS["空值檢查"] < rule < mixed


def test_widely_used_rule_ranks_first(repo: Path) -> None:
    write(repo, "app.Alone", f"class Alone {{{RULE}}}")
    write(repo, "app.Client", "class Client { Rule rule; }")
    commit(repo)
    assert names(tool.rank(repo, {})) == ["app.Rule", "app.Alone"]


def test_every_skipped_type_has_a_reason(repo: Path) -> None:
    write(repo, "app.Port", "interface Port { void send(); }")
    write(
        repo,
        "app.Rows",
        'interface Rows extends JpaRepository<Row, Long> { @Query("x") Row f(); }',
    )
    write(repo, "app.Setup", f"@Configuration class Setup {{{RULE}}}")
    write(repo, "app.Kind", "enum Kind { A, B }")
    write(repo, "app.Broken", "class Other {}")
    write(repo, "app.Host", f"class Host {{}}\nclass Guest {{{RULE}}}")
    write(repo, "app.Second", f"class Second {{{RULE}}}")
    commit(repo)

    result = tool.rank(repo, {"limit": 1})

    assert names(result) == ["app.Rule"]
    assert skipped(repo) == {
        "app.Second": tool.SKIPPED_LIMIT,
        "app.Point": tool.EXCLUDED_NO_LOGIC,
        "app.Port": tool.EXCLUDED_INTERFACE,
        "app.Rows": tool.EXCLUDED_REPOSITORY,
        "app.Setup": tool.EXCLUDED_CONFIGURATION,
        "app.Kind": tool.EXCLUDED_CONSTANTS,
        "app.Broken": tool.EXCLUDED_NO_TYPE,
        "app.Host": tool.EXCLUDED_NO_LOGIC,
        "app.Guest": tool.EXCLUDED_SHARED_FILE,
    }
    assert result["scanned"] == 1 + len(skipped(repo))
    assert sum(result["skipped"]["excluded"].values()) == 8
    assert git(repo, "status", "--porcelain") == ""
    report = json.loads(
        (repo / ".git/opencode-unit-test-ranking.json").read_text("utf-8")
    )
    assert report["head"] == git(repo, "rev-parse", "HEAD")


def test_existing_test_is_skipped_unless_named(repo: Path) -> None:
    write(repo, "app.RuleTest", "class RuleTest {}", test=True)
    commit(repo)
    assert names(tool.rank(repo, {})) == []
    assert skipped(repo)["app.Rule"] == tool.SKIPPED_TESTED
    result = tool.rank(repo, {"scope": ["Rule"]})
    assert result["selected"][0]["existing_test"] == "src/test/java/app/RuleTest.java"


def test_unmerged_test_branch_is_not_redone(repo: Path) -> None:
    git(repo, "checkout", "-q", "-b", "opencode/unit-test/anything")
    write(repo, "app.RuleTest", "class RuleTest {}", test=True)
    commit(repo)
    git(repo, "checkout", "-q", "main")
    assert names(tool.rank(repo, {})) == []
    assert skipped(repo)["app.Rule"] == tool.SKIPPED_BRANCH


def test_changed_since_only_ranks_changed_types_even_with_tests(repo: Path) -> None:
    write(repo, "app.Old", f"class Old {{{RULE}}}")
    write(repo, "app.RuleTest", "class RuleTest {}", test=True)
    commit(repo)
    git(repo, "tag", "v1")
    write(repo, "app.Rule", f"class Rule {{ int added; {RULE}}}")
    commit(repo)
    result = tool.rank(repo, {"changed_since": "v1"})
    assert names(result) == ["app.Rule"]
    assert result["in_scope"] == 1


def test_scope_accepts_class_and_package(repo: Path) -> None:
    write(repo, "app.sub.A", f"class A {{{RULE}}}")
    write(repo, "app.sub.B", f"class B {{{RULE}}}")
    write(repo, "app.subway.C", f"class C {{{RULE}}}")
    commit(repo)
    assert names(tool.rank(repo, {"scope": ["app.sub"], "limit": 1})) == ["app.sub.A"]
    assert names(tool.rank(repo, {"scope": ["app.sub"]})) == ["app.sub.A", "app.sub.B"]
    # 直接指定的類別就算沒有規則也照做，並附上原因。
    result = tool.rank(repo, {"scope": ["Point"]})
    assert names(result) == ["app.Point"]
    assert result["selected"][0]["reason"] == tool.EXCLUDED_NO_LOGIC


@pytest.mark.parametrize(
    "request_data",
    [
        {"scope": ["Missing"]},
        {"changed_since": "missing"},
        {"changed_since": "--output=x"},
        {"limit": 51},
    ],
)
def test_invalid_requests_are_rejected(repo: Path, request_data: dict) -> None:
    with pytest.raises(tool.RequestError):
        tool.rank(repo, request_data)


def test_sample_project_ranks_core_rules_first() -> None:
    types = sorted(tool.scan(ROOT), key=lambda t: -t.score)
    top = [t.simple_name for t in types if not t.excluded][:4]
    assert top == [
        "OrderPlacementService",
        "OrderLifecyclePolicy",
        "OrderQuoteService",
        "OrderPricingService",
    ]
    policy = next(t for t in types if t.simple_name == "OrderLifecyclePolicy")
    assert "docs/order-lifecycle-rules.md" in policy.specs
