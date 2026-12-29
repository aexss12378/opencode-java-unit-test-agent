from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

from unit_test_fixtures import add_upstream, plan_classes, skip_probe, workspace_targets
from prepare_unit_test_workspaces import (
    WORKTREE_DIRECTORY,
    RequestError,
    prepare,
    prepare_batch,
    repo_root,
)

SCRIPT = TOOLS / "prepare_unit_test_workspaces.py"
TARGETS = ["example.Foo", "example.Bar", "example.Baz"]


class PrepareUnitTestWorkspacesTest(unittest.TestCase):
    """用真的 Git 專案測試，不替換 Git 指令。"""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        # 不讀開發者自己的 Git 設定，避免簽章或 hooksPath 影響結果。
        environment = patch.dict(
            os.environ,
            {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"},
        )
        environment.start()
        self.addCleanup(environment.stop)

        self.marker = Path(temporary.name).resolve() / "marker"
        self.repo = Path(temporary.name).resolve() / "repo"
        self.repo.mkdir()
        (self.repo / "pom.xml").write_text("<project/>\n", encoding="utf-8")
        # 只模擬 effective-pom：沒有宣告 Java 版本的專案。
        (self.repo / "mvnw").write_text(
            "#!/bin/sh\nfor argument; do case $argument in\n"
            "-Doutput=*) echo '<project/>' > \"${argument#-Doutput=}\";;\nesac; done\n",
            encoding="utf-8",
        )
        (self.repo / "mvnw").chmod(0o755)
        (self.repo / ".gitignore").write_text(
            f"{WORKTREE_DIRECTORY}/\n", encoding="utf-8"
        )
        for name in TARGETS:
            self.write_source(name)
        self.git("init", "-q")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.com")
        self.commit()
        add_upstream(self.repo)

    def git(self, *arguments: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.repo), *arguments],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def write_source(self, name: str) -> None:
        source = self.repo.joinpath("src/main/java", *name.split(".")).with_suffix(".java")
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(f"class {source.stem} {{\n    void run() {{}}\n}}\n", encoding="utf-8")

    def commit(self) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "test")
        skip_probe(self.repo)

    def on_second_worktree(self, action: str) -> None:
        """第二個工作樹簽出檔案後執行 action；此時它已在磁碟上並完成登記。"""
        hook = self.repo / ".git/hooks/post-checkout"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(
            "#!/bin/sh\n"
            f"count='{self.marker}.count'\n"
            'echo x >> "$count"\n'
            '[ "$(wc -l < "$count")" -eq 2 ] || exit 0\n'
            f"{action}\n",
            encoding="utf-8",
        )
        hook.chmod(0o755)

    def worktree_directories(self) -> list[Path]:
        root = self.repo / WORKTREE_DIRECTORY
        return list(root.iterdir()) if root.exists() else []

    def registered_worktrees(self) -> list[str]:
        return [
            line.removeprefix("worktree ")
            for line in self.git("worktree", "list", "--porcelain").splitlines()
            if line.startswith("worktree ")
        ]

    def assert_no_worktree_left(self) -> None:
        self.assertEqual(self.worktree_directories(), [])
        self.assertEqual(self.registered_worktrees(), [str(self.repo)])
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_creates_one_detached_worktree_per_target(self) -> None:
        branches = self.git("branch", "--list")

        result = prepare(self.repo, TARGETS)

        items = result["worktrees"]
        self.assertEqual([item["target_class"] for item in items], TARGETS)
        paths = [self.repo / item["worktree"] for item in items]
        self.assertEqual(len(set(paths)), 3)
        self.assertCountEqual(
            self.registered_worktrees(), [str(self.repo), *map(str, paths)]
        )
        head = self.git("rev-parse", "HEAD")
        for path in paths:
            self.assertTrue((path / "pom.xml").is_file())
            self.assertEqual(self.git("-C", str(path), "rev-parse", "HEAD"), head)
            self.assertEqual(self.git("-C", str(path), "branch", "--show-current"), "")
        self.assertEqual(self.git("branch", "--list"), branches)
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_same_simple_name_in_different_packages_gets_separate_worktrees(
        self,
    ) -> None:
        for package in ("a", "b"):
            self.write_source(f"{package}.Foo")
        self.commit()
        result = prepare(self.repo, ["a.Foo", "b.Foo"])

        self.assertEqual(len({item["worktree"] for item in result["worktrees"]}), 2)

    def test_no_targets_creates_nothing(self) -> None:
        self.assertEqual(prepare(self.repo, [])["worktrees"], [])
        self.assert_no_worktree_left()

    def test_failure_midway_removes_finished_and_half_created_worktrees(self) -> None:
        self.on_second_worktree("echo 'hook broke' >&2; exit 1")

        with self.assertRaisesRegex(
            RequestError, r"無法建立 example\.Bar 的工作樹(.|\n)*hook broke"
        ):
            prepare(self.repo, TARGETS)

        self.assert_no_worktree_left()

    def test_failure_midway_keeps_worktrees_from_earlier_runs(self) -> None:
        earlier = prepare(self.repo, ["example.Foo"])["worktrees"][0]["worktree"]
        draft = self.repo / earlier / "Draft.java"
        draft.write_text("class Draft {}\n", encoding="utf-8")
        self.on_second_worktree("exit 1")

        with self.assertRaises(RequestError):
            prepare(self.repo, TARGETS)

        self.assertEqual(self.worktree_directories(), [self.repo / earlier])
        self.assertEqual(draft.read_text(encoding="utf-8"), "class Draft {}\n")

    def test_cancel_midway_removes_worktrees_and_reports_cancelled(self) -> None:
        plan_classes(self.repo, *TARGETS)
        self.on_second_worktree(f"touch '{self.marker}'; sleep 60")
        process = subprocess.Popen(
            [sys.executable, str(SCRIPT), "--repo", str(self.repo)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        self.addCleanup(process.kill)
        process.stdin.write(
            json.dumps(workspace_targets(*TARGETS))
        )
        process.stdin.close()
        process.stdin = None
        deadline = time.monotonic() + 20
        while not self.marker.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(self.marker.exists(), "沒有執行到第二個工作樹")

        process.send_signal(signal.SIGTERM)
        stdout, _ = process.communicate(timeout=20)

        self.assertEqual(process.returncode, 3)
        self.assertEqual(json.loads(stdout)["status"], "cancelled")
        self.assert_no_worktree_left()

    def test_refuses_uncommitted_or_untracked_files(self) -> None:
        for name in ("pom.xml", "Untracked.java"):
            with self.subTest(name):
                path = self.repo / name
                path.write_text("changed\n", encoding="utf-8")
                with self.assertRaisesRegex(RequestError, f"必須乾淨.*{name}"):
                    prepare(self.repo, TARGETS)
                self.assertEqual(self.worktree_directories(), [])
                self.git("stash", "-q", "--include-untracked")

    def test_refuses_duplicate_targets(self) -> None:
        targets = workspace_targets("example.Foo", "example.Foo")["targets"]
        with self.assertRaisesRegex(RequestError, "不得重複"):
            prepare_batch(self.repo, targets, [])

    def test_repo_root_requires_a_maven_project(self) -> None:
        self.assertEqual(repo_root(str(self.repo)), self.repo)

        (self.repo / "pom.xml").unlink()
        with self.assertRaisesRegex(RequestError, "沒有 pom.xml"):
            repo_root(str(self.repo))
        for name, tool in (("build.xml", "Ant"), ("build.gradle.kts", "Gradle")):
            (self.repo / name).write_text("")
            with self.assertRaisesRegex(RequestError, f"使用 {tool} 建置；目前只支援 Maven"):
                repo_root(str(self.repo))

        with self.assertRaisesRegex(RequestError, "不存在"):
            repo_root(str(self.repo / "missing"))


if __name__ == "__main__":
    unittest.main()
