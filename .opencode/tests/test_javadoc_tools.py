# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "tree-sitter==0.26.1",
#   "tree-sitter-java==0.23.5",
# ]
# ///

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

from apply_javadocs import apply
from javadoc_declarations import scan, strip_javadocs
from javadoc_fixtures import style_tool
from javadoc_worktree import JavadocError
from prepare_javadoc_workspace import java_files, prepare
from publish_javadocs import pr_body, publish
from pull_request_platforms import GitHubPublisher
from validate_javadocs import validate


def command(*arguments: str, cwd: Path) -> str:
    result = subprocess.run(
        arguments, cwd=cwd, text=True, capture_output=True, check=False
    )
    if result.returncode != 0:
        raise AssertionError(result.stdout + result.stderr)
    return result.stdout.strip()


class JavadocToolsTest(unittest.TestCase):
    def setUp(self) -> None:
        tool = patch("prepare_javadoc_workspace.prepare_style_tool", return_value=style_tool())
        tool.start()
        self.addCleanup(tool.stop)
        # 測試專案宣告 Java 11，但 mvnw 是替身，不需要真的安裝 JDK 11。
        patcher = patch("java_environment.installed_jdks", lambda: iter([(11, Path("/jdk-11"))]))
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_repo(self) -> tuple[tempfile.TemporaryDirectory[str], Path]:
        temporary = tempfile.TemporaryDirectory()
        root = Path(temporary.name)
        remote, repo = root / "remote.git", root / "repo"
        command("git", "init", "--bare", "--initial-branch=main", str(remote), cwd=root)
        command("git", "init", "--initial-branch=main", str(repo), cwd=root)
        command("git", "config", "user.name", "Javadoc Test", cwd=repo)
        command("git", "config", "user.email", "javadoc@example.invalid", cwd=repo)
        (repo / "src/main/java/example").mkdir(parents=True)
        (repo / "module-a/src/main/java/example").mkdir(parents=True)
        (repo / "pom.xml").write_text("<project/>\n", encoding="utf-8")
        (repo / "module-a/pom.xml").write_text("<project/>\n", encoding="utf-8")
        (repo / ".gitignore").write_text(
            "target/\njavadoc-worktrees/\n", encoding="utf-8"
        )
        wrapper = repo / "mvnw"
        wrapper.write_text(
            "#!/bin/sh\necho fixture-maven-ok JAVA_HOME=$JAVA_HOME\nfor argument; do case $argument in\n"
            "-Doutput=*) echo '<project><properties><maven.compiler.release>11</maven.compiler.release>"
            "</properties></project>' > \"${argument#-Doutput=}\";;\nesac; done\n",
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        (repo / "src/main/java/example/Sample.java").write_text(
            "package example;\n\n"
            "public class Sample<T> {\n"
            "    public String greet(String name) throws IllegalArgumentException {\n"
            "        return name;\n"
            "    }\n"
            "}\n",
            encoding="utf-8",
        )
        (repo / "module-a/src/main/java/example/Module.java").write_text(
            "package example;\npublic class Module {}\n", encoding="utf-8"
        )
        command("git", "add", ".", cwd=repo)
        command("git", "commit", "-m", "fixture", cwd=repo)
        command("git", "remote", "add", "origin", str(remote), cwd=repo)
        command("git", "push", "-u", "origin", "main", cwd=repo)
        return temporary, repo

    def test_scanners_survive_declarations_after_line_256(self) -> None:
        # 在另一個 Python 執行：問題重現時是直接當掉，會連測試程式一起中斷。
        script = (
            "import sys\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "import apply_javadocs, validate_javadocs\n"
            "count = 3000\n"
            "source = b'class Big {\\n' + b''.join(\n"
            "    b'  @Deprecated\\n  int f%d;\\n' % i for i in range(count)\n"
            ") + b'}\\n'\n"
            "expected = [('Big', 1)] + [(f'f{i}', 3 + 2 * i) for i in range(count)]\n"
            "for module in (validate_javadocs, apply_javadocs):\n"
            "    for _ in range(3):\n"
            "        found = module.scan(source, 'Big.java')\n"
            "        assert [(item.name, item.line) for item in found] == expected\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", script, str(TOOLS)],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_scanner_finds_visible_api(self) -> None:
        source = (
            b"package example;\n"
            b"public record Box<T>(T value) {\n"
            b"  protected T get() { return value; }\n"
            b"  private void hidden() {}\n"
            b"}\n"
        )
        declarations = scan(source, "src/main/java/example/Box.java")
        self.assertTrue(next(item for item in declarations if item.name == "Box").visible)
        self.assertTrue(next(item for item in declarations if item.name == "get").visible)
        self.assertFalse(next(item for item in declarations if item.name == "hidden").visible)

    def test_scan_reports_the_declaration_name_line_after_annotations(self) -> None:
        source = (
            b"@Deprecated\n"
            b"public class Sample {\n"
            b"  @Deprecated\n"
            b"  public void run() {}\n"
            b"}\n"
        )
        by_name = {
            item.name: item for item in scan(source, "src/main/java/example/Sample.java")
        }
        self.assertEqual(by_name["Sample"].line, 2)
        self.assertEqual(by_name["run"].line, 4)

    def test_git_lists_root_and_module_standard_java_paths(self) -> None:
        temporary, repo = self.make_repo()
        self.addCleanup(temporary.cleanup)
        self.assertEqual(
            java_files(repo),
            [
                "module-a/src/main/java/example/Module.java",
                "src/main/java/example/Sample.java",
            ],
        )

    def test_apply_rejects_comment_markers_and_leading_stars_atomically(self) -> None:
        temporary, repo = self.make_repo()
        self.addCleanup(temporary.cleanup)
        prepared = prepare(repo, {"target_path": "src/main/java/example/Sample.java"})
        worktree_name = prepared["worktree"]
        path = prepared["files"][0]["path"]
        source_path = repo / worktree_name / path
        before = source_path.read_bytes()
        declaration = next(
            item for item in scan(before, path) if item.name == "Sample"
        )
        for invalid in ("/** wrapped */", "Summary.\n * stray marker"):
            with self.subTest(invalid=invalid), self.assertRaises(JavadocError):
                apply(
                    repo,
                    {
                        "worktree": worktree_name,
                        "path": path,
                        "changes": [
                            {
                                "line": declaration.line,
                                "name": declaration.name,
                                "javadoc": invalid,
                            }
                        ],
                    },
                )
            self.assertEqual(source_path.read_bytes(), before)

    def test_maven_uses_the_java_version_declared_by_the_project(self) -> None:
        temporary, repo = self.make_repo()
        self.addCleanup(temporary.cleanup)
        jdks = [(21, Path("/jdk-21")), (11, Path("/jdk-11"))]
        with patch("java_environment.installed_jdks", lambda: iter(jdks)):
            prepared = prepare(repo, {"target_path": "src/main/java/example/Sample.java"})
            source = repo / prepared["worktree"] / prepared["files"][0]["path"]
            declarations = scan(source.read_bytes(), prepared["files"][0]["path"])
            texts = {
                "Sample": "A sample.\n\n@param <T> value type",
                "greet": "Returns the name.\n\n@param name the name\n@return the name\n"
                "@throws IllegalArgumentException never",
            }
            apply(
                repo,
                {
                    "worktree": prepared["worktree"],
                    "path": prepared["files"][0]["path"],
                    "changes": [
                        {"line": item.line, "name": item.name, "javadoc": texts[item.name]}
                        for item in declarations
                    ],
                },
            )
            result = validate(
                repo,
                {
                    "worktree": prepared["worktree"],
                    "file_results": [
                        {"path": item["path"], "status": "completed"} for item in prepared["files"]
                    ],
                },
            )
        self.assertIn("JAVA_HOME=/jdk-11", result["commands"][0]["output"])
        self.assertNotIn("java_note", result)

    def test_missing_java_version_stops_before_writing(self) -> None:
        temporary, repo = self.make_repo()
        self.addCleanup(temporary.cleanup)
        jdks = [(21, Path("/jdk-21")), (17, Path("/jdk-17"))]
        with (
            patch("java_environment.installed_jdks", lambda: iter(jdks)),
            self.assertRaisesRegex(JavadocError, "需要 JDK 11，但本機只找到 JDK 17、21"),
        ):
            prepare(repo, {})
        self.assertEqual(list((repo / "javadoc-worktrees").iterdir()), [])
        self.assertEqual(command("git", "branch", "--list", "opencode/*", cwd=repo), "")

    def test_apply_rejects_new_javadoc_on_hidden_declarations(self) -> None:
        temporary, repo = self.make_repo()
        self.addCleanup(temporary.cleanup)
        path = "src/main/java/example/Sample.java"
        source = "package example;\n\npublic class Sample {\n  /** Old. */\n  int old;\n  private int added;\n}\n"
        (repo / path).write_text(source, encoding="utf-8")
        command("git", "commit", "-am", "hidden", cwd=repo)
        command("git", "push", "origin", "main", cwd=repo)
        target = {"worktree": prepare(repo, {"target_path": path})["worktree"], "path": path}
        existing = {"line": 5, "name": "old", "javadoc": "New."}
        with self.assertRaisesRegex(JavadocError, "added@6"):
            apply(
                repo,
                {**target, "changes": [existing, {"line": 6, "name": "added", "javadoc": "No."}]},
            )
        # 原本就有的 Javadoc 仍可更正。
        apply(repo, {**target, "changes": [existing]})
        written = (repo / target["worktree"] / path).read_text(encoding="utf-8")
        self.assertIn("New.", written)
        self.assertNotIn("No.", written)

    def test_apply_validate_and_publish_javadoc_only_diff(self) -> None:
        temporary, repo = self.make_repo()
        self.addCleanup(temporary.cleanup)
        prepared = prepare(repo, {"target_path": "src/main/java/example/Sample.java"})
        worktree_name = prepared["worktree"]
        path = prepared["files"][0]["path"]
        worktree = repo / worktree_name
        before = (worktree / path).read_bytes()
        by_name = {
            item.name: item for item in scan(before, path)
        }

        with self.assertRaises(JavadocError):
            apply(
                repo,
                {
                    "worktree": worktree_name,
                    "path": path,
                    "changes": [
                        {
                            "line": by_name["Sample"].line,
                            "name": "Sample",
                            "javadoc": "A sample.",
                        },
                        {"line": 999, "name": "missing", "javadoc": "Missing."},
                    ],
                },
            )
        self.assertEqual((worktree / path).read_bytes(), before)

        result = apply(
            worktree,
            {
                "worktree": worktree_name,
                "path": path,
                "changes": [
                    {
                        "line": by_name["Sample"].line,
                        "name": "Sample",
                        "javadoc": "A sample type.\n\n@param <T> value type",
                    },
                    {
                        "line": by_name["greet"].line,
                        "name": "greet",
                        "javadoc": "Returns the supplied name.\n\n@param name supplied name\n@return supplied name\n"
                        "@throws IllegalArgumentException if the name is invalid",
                    },
                ],
            },
        )
        self.assertTrue(result["changed"])
        after = (worktree / path).read_bytes()
        self.assertEqual(
            strip_javadocs(before, path),
            strip_javadocs(after, path),
        )
        validation = validate(
            repo,
            {
                "worktree": worktree_name,
                "file_results": [{"path": path, "status": "completed"}],
            },
        )
        self.assertEqual(validation["changed_files"], [path])
        with (
            patch.object(GitHubPublisher, "check_ready"),
            patch.object(
                GitHubPublisher,
                "create_draft",
                return_value="https://github.example/pull/1",
            ),
            patch.object(
                GitHubPublisher,
                "verify",
                return_value={"isDraft": True},
            ),
        ):
            publication = publish(
                repo, {"worktree": worktree_name, "publisher": "github"}
            )
        self.assertEqual(publication["status"], "published")
        self.assertFalse(worktree.exists())

    def test_failed_file_is_restored_before_validation(self) -> None:
        temporary, repo = self.make_repo()
        self.addCleanup(temporary.cleanup)
        prepared = prepare(repo, {"target_path": "src/main/java/example/Sample.java"})
        worktree_name = prepared["worktree"]
        path = prepared["files"][0]["path"]
        declaration = next(
            item
            for item in scan((repo / worktree_name / path).read_bytes(), path)
            if item.name == "Sample"
        )
        apply(
            repo,
            {
                "worktree": worktree_name,
                "path": path,
                "changes": [
                    {
                        "line": declaration.line,
                        "name": declaration.name,
                        "javadoc": "A sample.",
                    }
                ],
            },
        )
        validation = validate(
            repo,
            {
                "worktree": worktree_name,
                "file_results": [
                    {"path": path, "status": "failed", "message": "fixture failure"}
                ],
            },
        )
        self.assertEqual(validation["changed_files"], [])
        self.assertEqual(publish(repo, {"worktree": worktree_name})["status"], "no-changes")

    def test_document_conflict_can_explain_missing_javadoc(self) -> None:
        temporary, repo = self.make_repo()
        self.addCleanup(temporary.cleanup)
        prepared = prepare(repo, {"target_path": "src/main/java/example/Sample.java"})
        worktree_name = prepared["worktree"]
        path = prepared["files"][0]["path"]
        declarations = [
            item
            for item in scan((repo / worktree_name / path).read_bytes(), path)
            if item.visible
        ]
        blocked = [
            {"line": item.line, "name": item.name, "reason": "fixture conflict"}
            for item in declarations
        ]
        validation = validate(
            repo,
            {
                "worktree": worktree_name,
                "file_results": [
                    {
                        "path": path,
                        "status": "completed",
                        "blocked_declarations": blocked,
                    }
                ],
            },
        )
        self.assertEqual(validation["failed_files"], [])
        self.assertEqual(
            validation["blocked_declarations"],
            [{"path": path, **item} for item in blocked],
        )
        self.assertIn("fixture conflict", pr_body(validation))

    def test_unreported_or_unknown_conflict_fails_the_file(self) -> None:
        for conflicts, reason in (
            ([], "Missing a Javadoc comment.（2 個）：Sample@3、greet@4"),
            ([{"line": 9999, "name": "Sample", "reason": "x"}], "找不到第 9999 行宣告"),
            ([{"line": 3, "name": "Sample", "reason": " "}], "缺少 line、name 或 reason"),
        ):
            with self.subTest(reason=reason):
                temporary, repo = self.make_repo()
                self.addCleanup(temporary.cleanup)
                prepared = prepare(
                    repo, {"target_path": "src/main/java/example/Sample.java"}
                )
                validation = validate(
                    repo,
                    {
                        "worktree": prepared["worktree"],
                        "file_results": [
                            {
                                "path": prepared["files"][0]["path"],
                                "status": "completed",
                                "blocked_declarations": conflicts,
                            }
                        ],
                    },
                )
                self.assertEqual(validation["blocked_declarations"], [])
                self.assertIn(reason, validation["failed_files"][0]["reason"])


if __name__ == "__main__":
    unittest.main()
