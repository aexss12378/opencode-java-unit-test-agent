"""確認模組、規格位置與編碼的判斷；不執行 Maven。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path, PurePosixPath

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".opencode/tools"))
sys.path.insert(0, str(ROOT / ".claude/hooks"))

import unit_test_guard
from maven_isolation import MODIFIED_POM_MARKER
from maven_layout import (
    LayoutError,
    build_root,
    documentation_files,
    find_module,
    is_source,
    is_specification,
    read_source,
    unsupported_modules,
)
from rank_unit_test_targets import EXCLUDED_DUPLICATE, EXCLUDED_NOT_MAVEN, RequestError, rank, scan
from read_unit_test_context import build_context, Project
from validate_unit_test import Target, unexpected_changes

LOGIC = "int run(int x) { if (x > 1) { return x + 1; } return x; }"


def write(path: Path, content: str, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding=encoding)


def modules(*names: str) -> str:
    listed = "".join(f"<module>{name}</module>" for name in names)
    return f"<project><modules>{listed}</modules></project>"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """core 與 group/web 在同一個建置範圍；tool 是獨立專案。"""
    write(tmp_path / "pom.xml", modules("core", "group"))
    write(tmp_path / "group/pom.xml", modules("web"))
    for module, name in (("core", "Core"), ("group/web", "Web"), ("tool", "Tool")):
        write(tmp_path / module / "pom.xml", "<project/>")
        write(
            tmp_path / module / f"src/main/java/app/{name}.java",
            f"package app;\nclass {name} {{ {LOGIC} }}\n",
        )
    return tmp_path


def test_module_and_build_root(repo: Path) -> None:
    for name, module, root in (
        ("app.Core", "core", "."),
        ("app.Web", "group/web", "."),
        ("app.Tool", "tool", "tool"),
    ):
        assert find_module(repo, name) == PurePosixPath(module)
        assert build_root(repo, PurePosixPath(module)) == (repo / root).resolve()
    with pytest.raises(LayoutError, match="找不到 app.Missing"):
        find_module(repo, "app.Missing")


def test_same_class_in_two_modules_is_not_guessed(repo: Path) -> None:
    write(repo / "tool/src/main/java/app/Core.java", f"package app;\nclass Core {{ {LOGIC} }}\n")
    with pytest.raises(LayoutError, match="core、tool"):
        find_module(repo, "app.Core")
    found = {item.name: item.excluded for item in scan(repo)}
    assert found == {"app.Core": EXCLUDED_DUPLICATE, "app.Web": None, "app.Tool": None}


def test_modules_that_cannot_be_built_are_listed(repo: Path) -> None:
    (repo / "tool/pom.xml").unlink()
    write(repo / "legacy/pom.xml", "<project><build><sourceDirectory>src</sourceDirectory></build></project>")
    assert {item.name: item.excluded for item in scan(repo)}["app.Tool"] == EXCLUDED_NOT_MAVEN
    assert unsupported_modules(repo) == ["legacy"]


def test_gradle_project_is_refused(tmp_path: Path) -> None:
    write(tmp_path / "build.gradle", "")
    write(tmp_path / "src/main/java/app/A.java", f"package app;\nclass A {{ {LOGIC} }}\n")
    with pytest.raises(RequestError, match="使用 Gradle 建置；目前只支援 Maven"):
        rank(tmp_path, {})


def test_context_prefers_the_module_of_the_target(repo: Path) -> None:
    write(repo / "group/web/src/main/java/app/Web.java", "package app;\nclass Web { Rate rate; Core core; }\n")
    write(repo / "core/src/main/java/app/Rate.java", "package app;\nclass Rate { int wrong; }\n")
    write(repo / "group/web/src/main/java/app/Rate.java", "package app;\nclass Rate { int right; }\n")
    project = Project(repo, find_module(repo, "app.Web"))
    context = build_context(project, project.load("app.Web"), "compact")
    assert "int right" in context and "int wrong" not in context
    # 其他模組的相依類別也讀得到。
    assert "相依類別 app.Core" in context


@pytest.mark.parametrize(
    ("location", "source", "specification"),
    [
        ("src/main/java/app/A.java#run", True, False),
        ("group/web/src/main/java/app/A.java#run", True, False),
        ("README.md:3", False, True),
        ("core/README.md:3", False, True),
        ("core/docs/rules.md:1-2", False, True),
        ("core/src/main/resources/application.yml:1", False, True),
        ("src/main/java/app/docs/A.java#run", True, False),
        ("src/test/java/app/ATest.java#run", False, False),
        ("pom.xml:1", False, False),
    ],
)
def test_locations(location: str, source: bool, specification: bool) -> None:
    assert is_source(location) is source
    assert is_specification(location) is specification


def test_module_documents_are_specifications(repo: Path) -> None:
    for name in ("README.md", "core/docs/rules.md", "group/web/README.adoc", "node_modules/x/README.md"):
        write(repo / name, "x")
    names = [path.relative_to(repo).as_posix() for path in documentation_files(repo)]
    assert names == ["README.md", "core/docs/rules.md", "group/web/README.adoc"]


def test_encoding(tmp_path: Path) -> None:
    file = tmp_path / "A.java"
    for encoding, declared in (("utf-8", None), ("big5", None), ("big5", "MS950"), ("gb18030", "GB18030")):
        write(
            tmp_path / "pom.xml",
            f"<project.build.sourceEncoding>{declared}</project.build.sourceEncoding>" if declared else "",
        )
        write(file, "許功蓋", encoding)
        assert read_source(file) == "許功蓋"


@pytest.mark.parametrize(
    ("path", "allowed"),
    [
        ("unit-test-worktrees/a/src/test/java/app/ATest.java", "allow"),
        ("unit-test-worktrees/a/group/web/src/test/java/app/ATest.java", "allow"),
        ("unit-test-worktrees/a/src/main/resources/src/test/x", "deny"),
        ("unit-test-worktrees/a/group/web/pom.xml", "deny"),
        ("group/web/src/test/java/app/ATest.java", "deny"),
    ],
)
def test_worker_can_only_edit_tests_of_any_module(tmp_path: Path, path: str, allowed: str) -> None:
    data = {
        "tool_name": "Write",
        "agent_type": "unit-test",
        "cwd": str(tmp_path),
        "tool_input": {"file_path": str(tmp_path / path)},
    }
    result = unit_test_guard.decide(data, tmp_path)
    assert result is not None and result[0] == allowed


def test_leftovers_of_an_interrupted_validation(repo: Path) -> None:
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgSign=false"]
    for arguments in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "x"]):
        subprocess.run([*git, *arguments], cwd=repo, check=True)
    test_file = "core/src/test/java/app/CoreTest.java"
    target = Target(repo, ".", "app.Core", "app.CoreTest", test_file, PurePosixPath("core"))
    write(repo / test_file, "x")
    # 專案沒有排除 target/，而且上次在改寫 pom.xml 後被強制中止。
    write(repo / "core/target/classes/x", "x")
    write(repo / "core/pom.xml", f"<project><!--{MODIFIED_POM_MARKER}--></project>")
    write(repo / "tool/pom.xml", "<project><changed/></project>")
    write(repo / "tool/src/target/x", "x")
    assert sorted(unexpected_changes(target)) == ["tool/pom.xml", "tool/src/target/x"]
    assert (repo / "core/pom.xml").read_text() == "<project/>"
