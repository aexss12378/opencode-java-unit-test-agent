"""型別檢查與 lint 看不到的約定：跨檔案、跨語言，或只有舊版工具才會出錯的地方。

每一項都對應過去真的發生過的錯誤，或同一類錯誤換個地方發生。
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import get_args

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / ".opencode/tools"
sys.path.insert(0, str(TOOLS))

import test_java_environment
from unit_test_pr_body import STATUS_TEXT
from unit_test_records import ValidationStatus

PYTHON_FILES = sorted([*TOOLS.glob("*.py"), *(ROOT / ".claude").rglob("*.py")])
INLINE_METADATA = re.compile(r"^# /// script\n((?:#.*\n)+?)# ///$", re.MULTILINE)
WORKFLOW = ROOT / ".github/workflows/tests.yml"
DOCUMENTS = [(ROOT / name).read_text("utf-8") for name in ("README.md", ".opencode/README.md")]
STATUSES = get_args(ValidationStatus)

# 有問題的 tree-sitter 讀取第 257 行以後的位置會少算一次參考，之後 Python 可能在任何地方當掉。
# 當掉的時機不固定，所以直接比對參考次數；在子行程執行，當掉時也不會影響其他測試。
READ_FAR_POSITION = """
import sys, types, tree_sitter, tree_sitter_java
parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_java.language()))
root = parser.parse(b"\\n" * 1000 + b"class Example {}").root_node
point = root.children[0].start_point
normal = types.SimpleNamespace(row=int("1000"))
sys.exit(sys.getrefcount(point.row) != sys.getrefcount(normal.row))
"""


def relative(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def inline_dependencies(path: Path) -> list[str]:
    match = INLINE_METADATA.search(path.read_text("utf-8"))
    if match is None:
        return []
    metadata = tomllib.loads(re.sub(r"^# ?", "", match[1], flags=re.MULTILINE))
    return list(metadata.get("dependencies", []))


def test_python_files_are_found() -> None:
    assert len(PYTHON_FILES) > 20


@pytest.mark.parametrize("path", PYTHON_FILES, ids=relative)
def test_tool_code_keeps_its_contracts(path: Path) -> None:
    module = ast.parse(path.read_text("utf-8"))
    for item in module.body:
        if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
            assert not item.name.startswith("test_"), (
                f"{item.name}：測試檔匯入後會被 pytest 當成測試執行，請換掉 test_ 開頭"
            )
    for node in ast.walk(module):
        if isinstance(node, ast.Constant):
            assert node.value not in ("-ntp", "--no-transfer-progress"), (
                "Maven 3.6.1 之前沒有這個參數，受測專案可能使用更舊的版本"
            )
        elif isinstance(node, ast.Subscript) and ast.unparse(node.value).endswith("Callable"):
            assert not ast.unparse(node.slice).startswith("(..."), (
                "Callable[..., X] 會關掉參數檢查，請改用 Protocol，寫法見 java_environment.RunCommand"
            )


def test_dependency_versions_match_the_ones_tested_in_ci() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    tested = set(project["dependency-groups"]["dev"])
    declared = {
        relative(path): inline_dependencies(path)
        for path in [*PYTHON_FILES, *Path(__file__).parent.glob("*.py")]
    }
    assert any(declared.values())
    for name, dependencies in declared.items():
        assert set(dependencies) <= tested, f"{name} 的版本和 pyproject.toml 不同"


def test_tree_sitter_reads_positions_after_line_256() -> None:
    result = subprocess.run([sys.executable, "-c", READ_FAR_POSITION], check=False)
    assert result.returncode == 0, "這一版 tree-sitter 讀取行號會讓 Python 當掉"


def test_ignored_files_are_not_committed() -> None:
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--ignored", "--exclude-standard"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    )
    assert result.stdout.splitlines() == []


def test_every_java_project_test_runs_in_ci() -> None:
    names = {
        name for name in dir(test_java_environment.LtsProjectsTest) if name.startswith("test_")
    }
    listed = re.findall(r"\btest: (test_\w+)", WORKFLOW.read_text("utf-8"))
    assert sorted(listed) == sorted(names)


def test_required_job_waits_for_every_other_job() -> None:
    """GitHub 只需要設定一個必過檢查；漏列的工作就算失敗也不會擋住合併。"""
    content = WORKFLOW.read_text("utf-8").split("\njobs:\n")[1]
    jobs = re.findall(r"^  ([\w-]+):$", content, re.MULTILINE)
    needs = re.search(r"^    needs: \[(.+)\]$", content, re.MULTILINE)
    assert needs is not None
    assert {*needs[1].split(", "), "passed"} == set(jobs)


def test_every_status_is_explained_to_the_agent_and_the_engineer() -> None:
    prompt = (ROOT / ".claude/agents/unit-test.md").read_text("utf-8")
    assert [status for status in STATUSES if f"`{status}`" not in prompt] == []
    assert sorted(STATUS_TEXT) == sorted(STATUSES)


def test_documented_settings_match_the_tools() -> None:
    pattern = re.compile(r"\bUNIT_TEST_[A-Z_]+[A-Z]\b")
    used = {name for path in PYTHON_FILES for name in pattern.findall(path.read_text("utf-8"))}
    assert {name for text in DOCUMENTS for name in pattern.findall(text)} == used


@pytest.mark.parametrize("text", DOCUMENTS, ids=["README", "工具說明"])
def test_documented_paths_exist(text: str) -> None:
    paths = re.findall(r"`((?:\.opencode|\.claude|\.github|docs|src)/[^`\s]*)`", text)
    assert paths
    assert [path for path in paths if not any(ROOT.glob(path.rstrip("/")))] == []
