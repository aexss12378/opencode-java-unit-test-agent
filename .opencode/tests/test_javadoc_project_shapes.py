"""用不同長相的 Maven 專案實跑 Javadoc 的準備、寫入與驗證。"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / ".opencode/tools"), str(ROOT / ".opencode/tests")]

from apply_javadocs import apply
from javadoc_worktree import JavadocError
from maven_layout import source_codec
from next_javadoc_files import next_files
from prepare_javadoc_workspace import prepare
from read_javadoc_part import read
from submit_javadoc_part import submit
from test_project_shapes import FEE, GIT, pom, write
from validate_javadocs import validate

JAVADOC = {
    "Fee": "計算手續費。",
    "Rate": "提供費率。",
    "total": "回傳加上手續費的金額。\n\n@param base 原始金額\n@return 總額",
    "fee": "回傳手續費。\n\n@return 手續費",
    "name": "回傳名稱。\n\n@return 名稱",
}
needs_maven = pytest.mark.skipif(
    not os.environ.get("JAVA_VERSIONS_TEST"),
    reason="需要網路與 JDK 17；設定 JAVA_VERSIONS_TEST=1 執行",
)


def commit(repo: Path) -> None:
    """建立含遠端的 repo；流程從遠端的預設分支開始。"""
    write(repo / ".gitignore", "target/\njavadoc-worktrees/\n")
    remote = repo.with_name("remote.git")
    for arguments in (
        ("init", "--quiet", "-b", "main"),
        ("init", "--quiet", "--bare", "-b", "main", str(remote)),
        ("add", "--all"),
        ("commit", "--quiet", "-m", "base"),
        ("remote", "add", "origin", str(remote)),
        ("push", "--quiet", "-u", "origin", "main"),
    ):
        subprocess.run([*GIT, *arguments], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "repo").mkdir()
    return tmp_path / "repo"


def declarations(source: str) -> list[dict[str, Any]]:
    found = []
    for number, line in enumerate(source.splitlines(), 1):
        match = re.search(r"public (?:static )?(?:class|int|String) (\w+)", line)
        if match:
            found.append({"line": number, "name": match[1], "javadoc": JAVADOC[match[1]]})
    return found


def document(repo: Path, prepared: dict[str, Any]) -> dict[str, Any]:
    """整個檔案一次寫完，再驗證。"""
    for item in prepared["files"]:
        source = (repo / prepared["worktree"] / item["path"]).read_text("utf-8")
        target = {"worktree": prepared["worktree"], "path": item["path"]}
        apply(repo, {**target, "changes": declarations(source)})
    results = [{"path": item["path"], "status": "completed"} for item in prepared["files"]]
    return validate(repo, {"worktree": prepared["worktree"], "file_results": results})


@needs_maven
def test_modules_and_separate_projects(repo: Path) -> None:
    modules = "<packaging>pom</packaging><modules><module>common</module><module>app</module></modules>"
    dependency = (
        "<dependency><groupId>example</groupId><artifactId>common</artifactId>"
        "<version>1</version></dependency>"
    )
    # 根目錄沒有 pom.xml，也沒有 mvnw；backend 是多模組，broken 是另一個編譯不過的專案。
    write(repo / "backend/pom.xml", pom("parent", test_library=None, extra=modules))
    write(repo / "backend/common/pom.xml", pom("common", parent="parent"))
    write(
        repo / "backend/common/src/main/java/example/common/Rate.java",
        "package example.common;\n\npublic class Rate {\n    public static int fee() {\n        return 5;\n    }\n}\n",
    )
    write(repo / "backend/app/pom.xml", pom("app", parent="parent", dependencies=dependency))
    write(
        repo / "backend/app/src/main/java/example/Fee.java",
        FEE.replace("base + 5", "base + example.common.Rate.fee()"),
    )
    write(repo / "broken/pom.xml", pom("broken"))
    write(repo / "broken/src/main/java/example/Broken.java", "class Broken { Missing missing; }\n")
    write(repo / "legacy/build.gradle", "")
    write(repo / "legacy/src/main/java/example/Old.java", "public class Old {}\n")
    commit(repo)

    prepared = prepare(repo, {})
    assert [item["path"] for item in prepared["files"]] == [
        "backend/app/src/main/java/example/Fee.java",
        "backend/common/src/main/java/example/common/Rate.java",
    ]
    reasons = {item["path"]: item["reason"] for item in prepared["skipped_files"]}
    assert "Broken.java" in reasons["broken/src/main/java/example/Broken.java"]
    assert "Gradle" in reasons["legacy/src/main/java/example/Old.java"]

    result = document(repo, prepared)
    assert result["status"] == "validated"
    assert len(result["changed_files"]) == 2
    assert {item["path"] for item in result["failed_files"]} == set(reasons)
    assert len(result["commands"]) == 1
    assert result["commands"][0]["command"].endswith("（在 backend）")


@needs_maven
def test_only_unsupported_projects_stop_with_the_reason(repo: Path) -> None:
    write(repo / "pom.xml", pom("broken"))
    write(repo / "src/main/java/example/Broken.java", "class Broken { Missing missing; }\n")
    commit(repo)
    with pytest.raises(JavadocError, match=r"Broken\.java"):
        prepare(repo, {})


@needs_maven
def test_javadoc_plugin_sees_other_modules(repo: Path) -> None:
    plugin = (
        "<plugin><artifactId>maven-javadoc-plugin</artifactId><version>3.11.2</version></plugin></plugins>"
    )
    modules = "<packaging>pom</packaging><modules><module>common</module><module>app</module></modules>"
    dependency = (
        "<dependency><groupId>example</groupId><artifactId>common</artifactId>"
        "<version>1</version></dependency>"
    )
    write(
        repo / "pom.xml",
        pom("parent", test_library=None, extra=modules).replace("</plugins>", plugin),
    )
    write(repo / "common/pom.xml", pom("common", parent="parent"))
    write(
        repo / "common/src/main/java/example/common/Rate.java",
        "package example.common;\n\npublic class Rate {\n    public static int fee() {\n        return 5;\n    }\n}\n",
    )
    write(repo / "app/pom.xml", pom("app", parent="parent", dependencies=dependency))
    write(
        repo / "app/src/main/java/example/Fee.java",
        FEE.replace("base + 5", "base + example.common.Rate.fee()"),
    )
    commit(repo)
    result = document(repo, prepare(repo, {"target_path": "app/src/main/java/example/Fee.java"}))
    assert [item["name"] for item in result["commands"]] == ["compile", "javadoc"]


@needs_maven
def test_big5_source_keeps_its_encoding(repo: Path) -> None:
    path = "src/main/java/example/Fee.java"
    write(repo / "pom.xml", pom("big5").replace("UTF-8", "Big5"))
    # 「許功蓋」的 Big5 第二個位元組是反斜線。
    source = FEE.replace(
        "}\n}", '}\n\n    public String name() {\n        return "許功蓋"; // 許功蓋\n    }\n}'
    )
    write(repo / path, source, encoding="big5")
    commit(repo)
    prepared = prepare(repo, {})
    target = {"worktree": prepared["worktree"], "path": path}

    # 子代理自己讀會是亂碼，所以小檔案也由工具轉好再給。
    assert "part: 1" in next_files(repo, {"worktree": prepared["worktree"]})["prompts"][0]
    assert "許功蓋" in str(read(repo, {**target, "part": 1}))
    changes = declarations(source)
    with pytest.raises(JavadocError, match="沒有「😀」這個字"):
        submit(
            repo,
            {**target, "part": 1, "changes": [{**changes[0], "javadoc": "手續費 😀。"}, *changes[1:]]},
        )
    submit(repo, {**target, "part": 1, "changes": changes})
    assert next_files(repo, {"worktree": prepared["worktree"]})["status"] == "all-reported"

    result = validate(repo, {"worktree": prepared["worktree"]})
    assert result["changed_files"] == [path], result
    written = (repo / prepared["worktree"] / path).read_bytes()
    assert "計算手續費。" in written.decode("cp950")
    without_javadoc = re.sub(r" */\*\*.*?\*/\n", "", written.decode("cp950"), flags=re.S)
    assert without_javadoc == source


def test_undeclared_encoding_is_detected(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    file = tmp_path / "A.java"
    assert source_codec("許功蓋".encode("big5"), file) == "cp950"
    assert source_codec("許功蓋".encode(), file) == "utf-8"
    write(tmp_path / "pom.xml", pom("x").replace("UTF-8", "Big5"))
    assert source_codec(b"class A {}", file) == "cp950"
