"""確認計畫不會漏掉候選、任務單由工具編號檢查，而且規則分批交付。"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from plan_unit_tests import plan_tests
from prepare_unit_test_workspaces import RequestError, build_briefs, prepare_batch
from read_unit_test_brief import read
from unit_test_brief import read_brief
from unit_test_fixtures import (
    account_for_specs,
    brief,
    inventory_item,
    plan_classes,
    save_inventory,
    add_upstream,
    skip_probe,
    source_path,
    workspace_targets,
)
from unit_test_plan import (
    PENDING,
    UNDECIDED,
    PlanError,
    classify,
    read_inventory,
    read_plan,
)
from unit_test_worktree import WorktreeError

A, B, C = "app.A", "app.B", "app.C"


def prepare(repo: Path, targets: list[dict]) -> dict:
    return prepare_batch(repo, targets, account_for_specs(repo, targets))


def git(repo: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        + list(arguments),
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    for name in (A, B, C):
        path = tmp_path / source_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"class {name[-1]} {{\n    void run() {{}}\n}}\n")
    (tmp_path / "src/main/java/app/State.java").write_text("enum State { ON, OFF }\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/rules.md").write_text("上限 500\n取位 HALF_UP\n", "utf-8")
    (tmp_path / "pom.xml").write_text("<project/>\n")
    (tmp_path / "mvnw").write_text(
        "#!/bin/sh\nfor argument; do case $argument in\n"
        "-Doutput=*) echo '<project/>' > \"${argument#-Doutput=}\";;\nesac; done\n"
    )
    (tmp_path / "mvnw").chmod(0o755)
    git(tmp_path, "init", "-q", "-b", "main")
    add_upstream(tmp_path)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "test")
    skip_probe(tmp_path)
    return tmp_path


def inventory(repo: Path, **changes: dict) -> None:
    """changes 的鍵是簡單名稱，例如 A={"requested": True}。"""
    save_inventory(
        repo,
        {n: inventory_item(repo, n, **changes.get(n[-1], {})) for n in (A, B, C)},
    )


def skip(name: str, reason: str = "只是轉呼叫") -> dict[str, str]:
    return {"target_class": name, "reason": reason}


def status(repo: Path, name: str) -> str:
    data = read_inventory(repo, git(repo, "rev-parse", "HEAD"))
    return classify(repo, data, read_plan(repo))[name].status


def test_plan_keeps_order_and_reports_what_is_left(repo: Path) -> None:
    inventory(repo)
    result = plan_tests(repo, {"targets": ["B", A], "skipped": [skip("C")]})
    assert result["remaining"] == {"count": 2, "next": [B, A]}
    assert result["undecided"] == 0
    assert "只是轉呼叫" in Path(result["report"]).read_text("utf-8")


@pytest.mark.parametrize(
    ("targets", "skipped", "changes", "message"),
    [
        ([A], [], {}, f"沒有決定：{B}、{C}"),
        ([A, B, C, A], [], {}, "只能決定一次"),
        ([A, B, C], [skip(A)], {}, "只能決定一次"),
        ([A, B], [skip(C, " ")], {}, "必須寫理由"),
        ([A, B], [skip(C)], {"C": {"requested": True}}, "不能略過"),
        ([A, B, C], [], {"C": {"in_scope": False}}, "不在這次的範圍"),
        (
            [A, B, C],
            [],
            {"C": {"unsupported": True, "excluded": "無法解析"}},
            "無法解析",
        ),
        ([A, B, "Missing"], [skip(C)], {}, "沒有這個型別"),
    ],
)
def test_incomplete_or_invalid_plan_is_rejected(
    repo: Path, targets: list, skipped: list, changes: dict, message: str
) -> None:
    inventory(repo, **changes)
    with pytest.raises(PlanError, match=message):
        plan_tests(repo, {"targets": targets, "skipped": skipped})
    assert read_plan(repo) == {}


def test_excluded_type_can_be_added_by_the_orchestrator(repo: Path) -> None:
    inventory(repo, C={"excluded": "沒有判斷"})
    plan_tests(repo, {"targets": [C, A, B], "skipped": []})
    assert status(repo, C) == PENDING


def test_decision_expires_when_source_changes(repo: Path) -> None:
    inventory(repo)
    plan_tests(repo, {"targets": [A], "skipped": [skip(B), skip(C)]})
    (repo / source_path(B)).write_text("class B {\n    void run() { int x; }\n}\n")
    git(repo, "commit", "-qam", "change")
    skip_probe(repo)
    with pytest.raises(PlanError, match="重新呼叫 rank_unit_test_targets"):
        plan_tests(repo, {"targets": [], "skipped": []})
    inventory(repo)
    assert status(repo, A) == PENDING
    assert status(repo, B) == UNDECIDED


def test_only_planned_types_can_be_prepared(repo: Path) -> None:
    inventory(repo)
    plan_tests(repo, {"targets": [A, B], "skipped": [skip(C)]})
    with pytest.raises(RequestError, match=f"plan_unit_tests 排入：{C}"):
        prepare(repo, workspace_targets(A, C)["targets"])
    result = prepare(repo, workspace_targets(A)["targets"])
    assert result["remaining"] == {"count": 1, "next": [B]}


def test_brief_is_numbered_stored_and_served_in_batches(repo: Path) -> None:
    plan_classes(repo, A)
    data = brief(A, count=6, specs=["docs/rules.md"], unclear=["上限是否含稅"])
    data["rules"][5] = {
        "rule": "剛好 500 可通過",
        "source": "docs/rules.md:1",
        "pitfall": "等於上限",
        "combinations": ["app.State"],
    }
    result = prepare(repo, [{"target_class": A, "brief": data}])
    request = {"target_class": A, "worktree": result["worktrees"][0]["worktree"]}

    first = read(repo, {**request, "batch": 1})
    assert [rule["id"] for rule in first["rules"]] == [f"R-0{n}" for n in range(1, 6)]
    assert first["batches"] == 2
    assert first["specs"] == ["docs/rules.md"]
    assert first["unclear"] == ["上限是否含稅"]
    assert "utf8_sources" not in first
    second = read(repo, {**request, "batch": 2})
    assert second["rules"] == [{**data["rules"][5], "id": "R-06", "basis": "spec"}]
    with pytest.raises(ValueError, match="1 到 2"):
        read(repo, {**request, "batch": 3})
    with pytest.raises(WorktreeError, match="沒有此型別"):
        read(repo, {**request, "target_class": B, "batch": 1})
    # 任務單不在工作樹的檔案裡，子代理的寫檔工具碰不到，也不會進 commit。
    worktree = repo / request["worktree"]
    assert git(worktree, "status", "--porcelain") == ""
    assert read_brief(worktree)["version"] == 1


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"rules": []}, "至少要有一條"),
        ({"specs": ["docs/missing.md"]}, "規格檔不存在"),
        ({"specs": ["docs/../pom.xml"]}, "不在允許的位置"),
        ({"rules": [{"rule": "x", "source": "docs/rules.md:99"}]}, "docs/rules.md"),
        ({"rules": [{"rule": "x", "source": f"{source_path(A)}#gone"}]}, "gone"),
        ({"rules": [{"rule": "x", "source": "pom.xml:1"}]}, "規則出處"),
        ({"rules": [{"rule": "x", "source": "docs/../pom.xml:1"}]}, "規則出處"),
        (
            {
                "rules": [
                    {
                        "rule": "x",
                        "source": "docs/rules.md:1",
                        "combinations": ["app.Missing"],
                    }
                ]
            },
            "app.Missing",
        ),
    ],
)
def test_brief_with_invented_references_is_rejected(
    repo: Path, changes: dict, message: str
) -> None:
    plan_classes(repo, A)
    with pytest.raises(RequestError, match=message):
        prepare(repo, [{"target_class": A, "brief": brief(A, **changes)}])
    assert not (repo / "unit-test-worktrees").exists()
    assert status(repo, A) == PENDING


def test_sources_that_are_not_utf8_get_a_readable_copy(repo: Path) -> None:
    source = 'class A {\n    String run() { return "許功蓋"; }\n}\n'
    (repo / source_path(A)).write_text(source, encoding="big5")
    git(repo, "commit", "-qam", "big5")
    skip_probe(repo)
    plan_classes(repo, A, B)
    worktrees = prepare(repo, workspace_targets(A, B)["targets"])["worktrees"]
    for name, item in zip((A, B), worktrees, strict=True):
        first = read(repo, {"target_class": name, "worktree": item["worktree"], "batch": 1})
        copies = repo / first["utf8_sources"]
        # 只複製需要轉換的檔案，原始檔不動。
        assert [path.relative_to(copies).as_posix() for path in copies.rglob("*.java")] == [source_path(A)]
        assert (copies / source_path(A)).read_text("utf-8") == source
        assert git(repo / item["worktree"], "status", "--porcelain") == ""


def test_brief_can_be_switched_off_for_comparison(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UNIT_TEST_BRIEF", "off")
    target = {"target_class": A, "brief": brief(A, specs=["docs/rules.md"])}
    result = build_briefs(repo, [target])[A]
    assert (result["rules"], result["specs"]) == ([], ["docs/rules.md"])
