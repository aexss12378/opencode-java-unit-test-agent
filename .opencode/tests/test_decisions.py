"""確認新增的決定沒有依據、也沒標明是推測時會被擋下。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import check_decisions as checker

SOURCE = "src/main/java/example/Loan.java"
SETTINGS = "src/main/resources/application.yml"
RULES = "docs/rules.md"
SPEC = "openspec/specs/loan/spec.md"
PROPOSAL = "openspec/changes/archive/2027-01-01-loan/proposal.md"
PLACE = f"{SOURCE}#late"
OVERDUE = "if (days > 30) return true;"


def loan(body: str) -> str:
    return f"class Loan {{\n    boolean late(int days, String kind) {{\n{body}\n        return false;\n    }}\n}}\n"


def record(*entries: str, why: str = "讀者常忘記還書") -> str:
    return "\n".join(["# loan", "", "## Why", "", why, "", "## 依據", "", *entries, ""])


class Project:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.git("init", "-q", "-b", "base")
        self.commit({SOURCE: loan(""), RULES: "# 規則\n\n借閱超過 30 天算逾期\n本數上限由館員決定\n"})
        self.git("checkout", "-q", "-b", "work")

    def git(self, *arguments: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
             "-c", "commit.gpgSign=false", *arguments],
            cwd=self.root, check=True, capture_output=True,
        )

    def commit(self, files: dict[str, str]) -> None:
        for path, content in files.items():
            file = self.root / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(content, encoding="utf-8")
        self.git("add", "--all")
        self.git("commit", "-qm", "change")

    def start_from(self, files: dict[str, str]) -> None:
        self.git("checkout", "-q", "base")
        self.commit(files)
        self.git("checkout", "-q", "-B", "work")

    def problems(self) -> list[str]:
        self.found = checker.find_decisions(self.root, "base")
        return [pending.problem for pending in self.found.pending]


@pytest.fixture
def project(tmp_path: Path) -> Project:
    return Project(tmp_path)


def test_new_decision_needs_a_guess_mark(project: Project) -> None:
    project.commit({SOURCE: loan(f"        {OVERDUE}")})
    assert project.problems() == ["沒有說明依據"]
    text = checker.report(project.found)
    assert f"`{SOURCE}:3`" in text
    assert f"- `{PLACE}`：`{OVERDUE}` ← " in text

    project.commit({SOURCE: loan(f"        // 推測：\n        {OVERDUE}")})
    assert project.problems() == ["沒有說明依據"]

    for mark in ("// 推測：先用 30 天", "// 推測: 先用 30 天\n        // 補充", "// Inferred: 30 days"):
        project.commit({SOURCE: loan(f"        {mark}\n        {OVERDUE}")})
        assert project.problems() == []
        assert len(project.found.guesses) == 1
    assert "這次新增 1 個推測" in checker.report(project.found)


def test_mark_only_covers_the_next_statement(project: Project) -> None:
    project.commit({SOURCE: loan(f"        // 推測：30 天\n        {OVERDUE}\n        if (days < 0) return true;")})
    assert [pending.item.line for pending in (project.problems(), project.found)[1].pending] == [5]


@pytest.mark.parametrize(
    ("entry", "problem"),
    [
        (f"規格 `{RULES}:3`", None),
        (f"規格 `{RULES}:4`", "沒有寫 30"),
        (f"規格 `{RULES}:4`（一個月換算成 30 天）", None),
        (f"規格 `{RULES}:9`", "行號超出範圍"),
        ("規格 `docs/none.md:1`", "找不到檔案"),
        (f"規格 `{SOURCE}#late`", "依據必須是"),
        (f"規格 `{SETTINGS}:1`", "依據必須是"),
        ("改寫自 `if (days > 99) return true;`", "改動前沒有這段程式"),
        ("老闆說的", "沒有說明依據"),
    ],
)
def test_source_is_checked(project: Project, entry: str, problem: str | None) -> None:
    project.commit(
        {SOURCE: loan(f"        {OVERDUE}"), SETTINGS: "a: b", PROPOSAL: record(f"- `{PLACE}`：`{OVERDUE}` ← {entry}")}
    )
    found = project.problems()
    assert found == [] if problem is None else problem in found[0]


def test_record_needs_a_reason_and_must_be_new(project: Project) -> None:
    line = f"- `{PLACE}`：`{OVERDUE}` ← 規格 `{RULES}:3`"
    project.commit({SOURCE: loan(f"        {OVERDUE}"), PROPOSAL: record(line, why="<!-- 原因 -->")})
    assert project.problems() == ["沒有說明依據"]
    project.start_from({PROPOSAL: record(line)})
    project.commit({SOURCE: loan(f"        {OVERDUE}"), PROPOSAL: record(line, why="改一下")})
    assert project.problems() == ["沒有說明依據"]


def test_spec_written_in_the_same_change_is_pointed_out(project: Project) -> None:
    def entry(note: str) -> str:
        return record(f"- `{PLACE}`：`{OVERDUE}` ← 規格 `docs/new.md:1`{note}")

    project.commit({SOURCE: loan(f"        {OVERDUE}"), "docs/new.md": "超過 30 天\n", PROPOSAL: entry("")})
    assert "同一次改動才寫的" in project.problems()[0]
    project.commit({PROPOSAL: entry("（這次新增）")})
    assert project.problems() == []
    project.commit({"docs/new.md": "太久\n"})
    assert "沒有寫 30" in project.problems()[0]


def test_existing_code_is_left_alone(project: Project) -> None:
    project.start_from({SOURCE: loan(f"        {OVERDUE}")})
    # 改格式、加註解、搬到別的檔案都不算新的決定。
    project.commit({SOURCE: loan("        if (days\n            > 30) { // 逾期\n            return true;\n        }")})
    assert project.problems() == []
    project.git("rm", "-q", SOURCE)
    project.commit({SOURCE.replace("Loan", "Moved"): loan(f"        {OVERDUE}").replace("Loan", "Moved")})
    assert project.problems() == []


def test_rewritten_code_can_point_to_the_original(project: Project) -> None:
    project.start_from({SOURCE: loan(f"        {OVERDUE}")})

    def rewrite(code: str) -> dict[str, str]:
        line = f"- `{PLACE}`：`{code}` ← 改寫自 `{OVERDUE}`"
        return {SOURCE: loan(f"        {code}"), PROPOSAL: record(line)}

    project.commit(rewrite("if (age > 30) return true;"))
    assert project.problems() == []
    project.commit(rewrite("if (days > 31) return true;"))
    assert "沒有 31" in project.problems()[0]


def test_guess_cannot_silently_become_a_rule(project: Project) -> None:
    marked = loan(f"        // 推測：先用 -- 30 天\n        {OVERDUE}")
    project.start_from({SOURCE: marked})
    project.commit({"docs/other.md": "x"})
    assert project.problems() == []
    project.commit({SOURCE: loan(f"        {OVERDUE}")})
    assert "沒有確認就拿掉了" in project.problems()[0]
    project.commit({SPEC: "<!-- 確認的推測：別的 -->\n"})
    assert "沒有確認就拿掉了" in project.problems()[0]
    project.commit({SPEC: "<!-- 確認的推測：先用 — 30 天 -->\n"})
    assert project.problems() == []


def test_settings_are_checked(project: Project) -> None:
    project.start_from({SETTINGS: "loan:\n  days: 30\n"})
    project.commit({SETTINGS: "loan:\n  days: 30\n  limit: ${LIMIT:5} # 本\n  name: main\n  strict: true\n"})
    assert project.problems() == ["沒有說明依據"] * 2
    assert project.found.pending[0].item.place == f"{SETTINGS}#limit"
    project.commit(
        {SETTINGS: "loan:\n  days: 30\n  # 推測：先用 5 本\n  limit: ${LIMIT:5}\n  name: main\n  strict: true # 推測：從嚴\n"}
    )
    assert project.problems() == []


def test_tests_and_documents_are_not_checked(project: Project) -> None:
    project.commit({"src/test/java/example/LoanTest.java": loan(f"        {OVERDUE}"), RULES: "超過 9 天"})
    assert project.problems() == []


def test_unfinished_work_is_not_reported_as_passing(project: Project) -> None:
    project.commit({SOURCE: "class Loan { int x = ; }"})
    with pytest.raises(checker.RequestError, match=SOURCE):
        project.problems()
    (project.root / SOURCE).write_text(loan(f"        {OVERDUE}"), "utf-8")
    with pytest.raises(checker.RequestError, match="還有沒提交"):
        project.problems()


@pytest.mark.parametrize(
    ("code", "specification", "missing"),
    [
        ("if (rate > 0.15)", "折扣 15%", []),
        ("if (count > 2)", "超過兩本", []),
        ('new BigDecimal("0.9")', "打九折", ["0.9"]),
        ('throw new X("limit 99")', "拒絕", []),
        ("x = 1_000L;", "滿 1,000 元", []),
        ("if (count > 0)", "必須大於零", []),
    ],
)
def test_numbers_are_compared_with_the_spec(code: str, specification: str, missing: list[str]) -> None:
    assert checker.missing_numbers(code, specification) == missing


def codes(project: Project, body: str) -> list[str]:
    project.commit({SOURCE: body})
    project.problems()
    return [pending.item.code for pending in project.found.pending]


def test_kinds_of_decisions(project: Project) -> None:
    found = codes(project, """
class Loan {
    static final long serialVersionUID = 42L;
    static final int LIMIT = 5;
    BigDecimal rate = new BigDecimal("0.9");
    enum Level { GOLD(10), BASIC(0); Level(int books) { } }
    boolean allowed(Kind kind, String name) {
        if (name == null) { throw new IllegalArgumentException("name"); }
        for (int i = 0; i < name.length(); i++) { use(i); }
        while (tries < 3) { tries++; }
        String branch = branches.getOrDefault(name, "main");
        try { send(); } catch (IOException error) { } catch (Exception error) { throw new Failure(error); }
        names.stream().filter(item -> { if (item.isVip()) { return true; } return false; }).count();
        total.setScale(0, RoundingMode.DOWN);
        switch (kind) {
            case BOOK: return true;
            default: break;
        }
        return names.contains(name);
    }
    public int hashCode() { return 31; }
}
""")
    assert found == [
        "static final int LIMIT = 5;",
        'BigDecimal rate = new BigDecimal("0.9");',
        "GOLD(10)",
        "while (tries < 3)",
        'String branch = branches.getOrDefault(name, "main");',
        "catch (IOException error) {}",
        "catch (Exception error) throw new Failure(error);",
        "names.stream().filter(item -> {…}).count();",
        "if (item.isVip()) return true;",
        "total.setScale(0, RoundingMode.DOWN);",
        "case BOOK: return true;",
        "default:",
        "return names.contains(name);",
    ]


def test_ci_fails_even_when_no_rule_changed(project: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    import check_rule_changes

    monkeypatch.setattr(sys, "argv", ["check", "--repo", str(project.root), "--base", "base"])
    monkeypatch.setattr(
        check_rule_changes, "find_changes", lambda _repo, _base: {"base": "", "head": "", "rules": []}
    )
    project.commit({SOURCE: loan(f"        {OVERDUE}")})
    assert check_rule_changes.main() == 1
    project.commit({SOURCE: loan(f"        // 推測：30 天\n        {OVERDUE}")})
    assert check_rule_changes.main() == 0
