"""確認規格沒讀完、或有一份沒交代時不能派工；用真的 Git 專案與 rank、prepare 工具測試。"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
import read_unit_test_specs as specs
from prepare_unit_test_workspaces import RequestError, prepare_batch
from read_unit_test_specs import class_name_in, read_part
from unit_test_fixtures import add_upstream, brief, plan_classes, skip_probe, source_path
from unit_test_worktree import WorktreeError, read_run, run_file

PATRON = "app.Patron"
RULES = "docs/lending/rules.md"


def git(repo: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *arguments],
        check=True,
        capture_output=True,
    )


def commit(repo: Path) -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "test")
    skip_probe(repo)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    files = {
        source_path(PATRON): "class Patron {\n    void run() {}\n}\n",
        "README.md": "# 圖書館\n最多預約五本\n",
        RULES: "# Rules\nA patron pays before leaving.\n",
        "docs/deploy.adoc": "部署步驟\n",
        "docs/old.pdf": "%PDF",
        "docs/diagram.png": "png",
        "pom.xml": "<project/>\n",
        "mvnw": "#!/bin/sh\nfor argument; do case $argument in\n"
        "-Doutput=*) echo '<project/>' > \"${argument#-Doutput=}\";;\nesac; done\n",
    }
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, "utf-8")
    (tmp_path / "mvnw").chmod(0o755)
    git(tmp_path, "init", "-q", "-b", "main")
    add_upstream(tmp_path)
    commit(tmp_path)
    plan_classes(tmp_path, PATRON)
    return tmp_path



def test_confirmed_rules_must_be_read_too(repo: Path) -> None:
    confirmed = repo / "openspec/specs/book-hold/spec.md"
    confirmed.parent.mkdir(parents=True)
    confirmed.write_text("#### Scenario: 剛好 5 本\n", encoding="utf-8")
    assert "openspec/specs/book-hold/spec.md" in specs.specification_files(repo)[0]


def prepare(repo: Path, *unused: str, source: str = "README.md:2") -> dict[str, Any]:
    target = {"target_class": PATRON, "brief": brief(PATRON, rules=[{"rule": "x", "source": source}])}
    return prepare_batch(
        repo,
        [target],
        [{"path": path, "reason": "看過了，和讀者預約無關"} for path in unused],
    )


def test_content_has_line_numbers_and_unreadable_files_are_reported(repo: Path) -> None:
    result = read_part(repo, 1)
    assert result["files"] == ["README.md", "docs/deploy.adoc", RULES]
    assert result["unreadable"] == ["docs/old.pdf"]
    assert result["unread_parts"] == []
    assert f"=== {RULES} ===\n1: # Rules\n2: A patron pays" in result["content"]


def test_specs_must_be_read_before_dispatch(repo: Path) -> None:
    with pytest.raises(RequestError, match="規格還沒讀完.*part 1"):
        prepare(repo, RULES, "docs/deploy.adoc")
    assert not (repo / "unit-test-worktrees").exists()


def test_overlooked_spec_blocks_dispatch(repo: Path) -> None:
    read_part(repo, 1)
    with pytest.raises(RequestError, match=f"沒有規則引用這份規格.*{RULES}"):
        prepare(repo, "docs/deploy.adoc")
    result = prepare(repo, "docs/deploy.adoc", RULES)
    run = read_run(run_file(repo, result["run_id"]))
    assert run is not None
    assert {item["path"]: item["mentions"] for item in run["unused_specs"]} == {
        "docs/deploy.adoc": [],
        RULES: ["Patron"],
    }
    assert run["unreadable_specs"] == ["docs/old.pdf"]


@pytest.mark.parametrize(
    ("unused", "message"),
    [
        ((RULES, "docs/deploy.adoc", "docs/none.md"), "不在規格清單.*docs/none.md"),
        ((RULES, "docs/deploy.adoc", RULES), "重複填寫"),
        ((RULES, "docs/deploy.adoc", "README.md"), "已經有規則引用.*README.md"),
    ],
)
def test_unused_specs_must_match_the_files(
    repo: Path, unused: tuple[str, ...], message: str
) -> None:
    read_part(repo, 1)
    with pytest.raises(RequestError, match=message):
        prepare(repo, *unused)


def test_changed_specs_must_be_read_again(repo: Path) -> None:
    read_part(repo, 1)
    (repo / RULES).write_text("新規則\n", "utf-8")
    commit(repo)
    plan_classes(repo, PATRON)
    with pytest.raises(RequestError, match="規格還沒讀完"):
        prepare(repo, RULES, "docs/deploy.adoc")


def test_forgotten_reading_must_be_repeated(repo: Path) -> None:
    read_part(repo, 1)
    specs.forget_reading(repo)
    with pytest.raises(RequestError, match="規格還沒讀完"):
        prepare(repo, RULES, "docs/deploy.adoc")


def test_long_specs_are_split_without_losing_lines(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = [f"第 {n} 條規則" for n in range(1, 60)]
    (repo / RULES).write_text("\n".join(lines), "utf-8")
    monkeypatch.setattr(specs, "MAX_BYTES", 400)
    first = read_part(repo, 1)
    assert first["unread_parts"] == list(range(2, first["parts"] + 1))
    parts = [read_part(repo, n)["content"] for n in range(1, first["parts"] + 1)]
    assert max(len(part.encode()) for part in parts) <= 400 + len(f"=== {RULES} ===\n")
    text = "\n".join(parts)
    assert [n for n, line in enumerate(lines, start=1) if f"\n{n}: {line}\n" not in text] == []
    assert all(part.startswith("=== ") for part in parts)
    assert read_part(repo, 1)["unread_parts"] == []
    with pytest.raises(WorktreeError, match="part 必須在"):
        read_part(repo, first["parts"] + 1)


def test_project_without_specs_can_dispatch(repo: Path) -> None:
    git(repo, "rm", "-q", "-r", "README.md", "docs")
    commit(repo)
    plan_classes(repo, PATRON)
    assert read_part(repo, 1)["status"] == "no-specs"
    assert prepare(repo, source=f"{source_path(PATRON)}#run")["run_id"]


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("OrderQuote 的規則", True),
        ("Each order quote expires", True),
        ("order-quotes", True),
        ("orderquoted", False),
        ("order", False),
    ],
)
def test_class_name_is_found_in_prose(tmp_path: Path, text: str, found: bool) -> None:
    (tmp_path / "a.md").write_text(text, "utf-8")
    assert class_name_in(tmp_path, "a.md", ["app.OrderQuote"]) == (["OrderQuote"] if found else [])
