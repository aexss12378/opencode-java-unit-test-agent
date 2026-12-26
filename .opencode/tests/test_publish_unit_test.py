from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

from unit_test_worktree import append_validation, content_hash
from pull_request_platforms import (
    AZURE_DESCRIPTION_LIMIT,
    AzureRepository,
    PlatformError,
    azure_description,
    parse_azure_repository,
    platform_from_host,
    split_remote,
)

FAKE_CLI = """#!{python}
import json, os, sys
with open(os.environ["FAKE_CLI_LOG"], "a", encoding="utf-8") as stream:
    stream.write(json.dumps([os.path.basename(sys.argv[0]), *sys.argv[1:]]) + "\\n")
if os.path.basename(sys.argv[0]) == "az":
    if sys.argv[1] == "extension":
        sys.exit(int(os.environ.get("FAKE_AZ_EXTENSION_EXIT", "0")))
    print(json.dumps({{"pullRequestId": 42}}))
elif os.path.basename(sys.argv[0]) == "glab":
    print("!7 test\\n https://git.example.com/team/app/-/merge_requests/7")
else:
    print("https://github.com/team/app/pull/3")
"""


def azure(url: str) -> AzureRepository:
    return parse_azure_repository(*split_remote(url))


class RemoteParsingTest(unittest.TestCase):
    def test_platform_is_detected_from_known_hosts_only(self) -> None:
        for url, expected in {
            "https://github.com/team/app.git": "github",
            "git@github.com:team/app.git": "github",
            "ssh://git@gitlab.example.com:2222/team/sub/app.git": "gitlab",
            "https://gitlab.com/team/app": "gitlab",
            "https://me@dev.azure.com/org/project/_git/app": "azure-devops",
            "git@ssh.dev.azure.com:v3/org/project/app": "azure-devops",
            "https://org.visualstudio.com/project/_git/app": "azure-devops",
            "https://git.example.com/team/app.git": None,
            "https://notgithub.example.com/team/app.git": None,
            "/srv/git/app.git": None,
        }.items():
            with self.subTest(url=url):
                self.assertEqual(platform_from_host(split_remote(url)[0]), expected)

    def test_azure_remote_forms_resolve_to_the_same_repository(self) -> None:
        expected = AzureRepository("org", "My Project", "app")
        for url in (
            "https://me@dev.azure.com/org/My%20Project/_git/app",
            "git@ssh.dev.azure.com:v3/org/My%20Project/app",
            "https://org.visualstudio.com/My%20Project/_git/app",
            "https://org.visualstudio.com/DefaultCollection/My%20Project/_git/app",
            "org@vs-ssh.visualstudio.com:v3/org/My%20Project/app",
        ):
            with self.subTest(url=url):
                self.assertEqual(azure(url), expected)
        self.assertEqual(
            azure("https://dev.azure.com/org/_git/app"),
            AzureRepository("org", "app", "app"),
        )
        self.assertEqual(
            expected.pull_request_url(42),
            "https://dev.azure.com/org/My%20Project/_git/app/pullrequest/42",
        )

    def test_self_hosted_azure_devops_server_is_rejected(self) -> None:
        with self.assertRaisesRegex(PlatformError, "Azure DevOps Server"):
            azure("https://tfs.example.com/tfs/Collection/project/_git/app")

    def test_azure_description_is_limited_in_utf16_units(self) -> None:
        exact = "a" * AZURE_DESCRIPTION_LIMIT
        self.assertEqual(azure_description(exact), exact)
        for body in (exact + "a", "😀" * AZURE_DESCRIPTION_LIMIT):
            limited = azure_description(body)
            self.assertLessEqual(
                len(limited.encode("utf-16-le")) // 2, AZURE_DESCRIPTION_LIMIT
            )
            self.assertIn("已省略", limited)


class PublishUnitTestTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "repo"
        self.bare = self.root / "remote.git"
        self.log = self.root / "cli.log"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.command("git", "init", "-q", "--bare", "-b", "main", str(self.bare))
        self.command("git", "init", "-q", "-b", "main", str(self.repo))
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        (self.repo / ".gitignore").write_text("unit-test-worktrees/\n")
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")
        self.git("remote", "add", "origin", str(self.bare))
        self.git("push", "-qu", "origin", "main")
        self.worktree = self.repo / "unit-test-worktrees/foo-1"
        self.git("worktree", "add", "-q", "--detach", str(self.worktree), "HEAD")
        self.test = self.worktree / "src/test/java/example/FooTest.java"
        self.test.parent.mkdir(parents=True)
        self.test.write_text("class FooTest {}\n")
        self.record("validation-passed")

    def record(self, status: str, target_class: str = "example.Foo") -> None:
        append_validation(
            self.worktree,
            {
                "status": status,
                "target_class": target_class,
                "test_sha256": content_hash(self.test),
            },
        )

    def command(self, *arguments: str) -> str:
        return subprocess.run(
            arguments, cwd=self.root, text=True, capture_output=True, check=True
        ).stdout.strip()

    def git(self, *arguments: str) -> str:
        return self.command("git", "-C", str(self.repo), *arguments)

    def publish(self, *installed: str, **environment: str) -> dict[str, object]:
        for name in installed:
            executable = self.bin / name
            executable.write_text(FAKE_CLI.format(python=sys.executable))
            executable.chmod(0o755)
        # PATH 只放假 CLI 與 git，確保不會呼叫到真的平台 CLI。
        git = self.bin / "git"
        if not git.exists():
            git.symlink_to(self.command("which", "git"))
        result = subprocess.run(
            [sys.executable, str(TOOLS / "publish_unit_test.py"), "--repo", str(self.repo)],
            input=json.dumps(
                {"target_class": "example.Foo", "worktree": "unit-test-worktrees/foo-1"}
            ),
            env={
                **os.environ,
                "PATH": str(self.bin),
                "FAKE_CLI_LOG": str(self.log),
                "PYTHONDONTWRITEBYTECODE": "1",
                **environment,
            },
            text=True,
            capture_output=True,
            check=False,
        )
        return json.loads(result.stdout)

    def calls(self) -> list[list[str]]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text("utf-8").splitlines()]

    def remote_branches(self) -> list[str]:
        return self.command(
            "git", "-C", str(self.bare), "for-each-ref", "--format=%(refname:short)"
        ).splitlines()

    def test_configured_platform_creates_a_draft_after_pushing(self) -> None:
        for platform, cli, url in (
            ("github", "gh", "https://github.com/team/app/pull/3"),
            ("gitlab", "glab", "https://git.example.com/team/app/-/merge_requests/7"),
        ):
            with self.subTest(platform=platform):
                self.setUp()
                self.git("config", "opencode.platform", platform)
                result = self.publish(cli)
                self.assertEqual(result["status"], "draft-pr-created", result)
                self.assertEqual(result["platform"], platform)
                self.assertEqual(result["pr_url"], url)
                (call,) = self.calls()
                self.assertEqual(call[0], cli)
                self.assertIn("--draft", call)
                self.assertIn("main", call)
                self.assertIn("opencode/unit-test/foo-1", call)
                self.assertIn("opencode/unit-test/foo-1", self.remote_branches())

    def test_azure_creates_a_draft_in_the_repository_of_the_remote(self) -> None:
        # 推送仍走本機 bare repo，只有讀取到的 remote 網址是 Azure DevOps。
        url = "https://dev.azure.com/org/project/_git/app"
        wrapper = self.bin / "git"
        real_git = self.command("which", "git")
        wrapper.write_text(
            "#!/bin/sh\n"
            f'case "$*" in *"remote get-url"*) echo {url};; '
            f'*) exec {real_git} "$@";; esac\n'
        )
        wrapper.chmod(0o755)
        result = self.publish("az")
        self.assertEqual(result["platform"], "azure-devops", result)
        self.assertEqual(result["pr_url"], f"{url}/pullrequest/42")
        create = self.calls()[-1]
        self.assertEqual(create[create.index("--draft") + 1], "true")
        self.assertIn("--organization=https://dev.azure.com/org", create)
        self.assertIn("--project=project", create)
        self.assertIn("--repository=app", create)

    def assert_nothing_was_published(
        self, result: dict[str, object], status: str = "publication-failed"
    ) -> None:
        self.assertEqual(result["status"], status, result)
        self.assertEqual(self.remote_branches(), ["main"])
        self.assertEqual(self.git("branch", "--list", "opencode/*"), "")

    def test_only_the_latest_validated_content_can_be_published(self) -> None:
        self.git("config", "opencode.platform", "github")

        self.record("mutation-survived")
        self.assert_nothing_was_published(self.publish("gh"), "validation-required")

        self.record("validation-passed")
        self.test.write_text("class FooTest { int changed; }\n")
        self.assert_nothing_was_published(self.publish("gh"), "validation-required")

        self.record("validation-passed", "example.Other")
        self.assert_nothing_was_published(self.publish("gh"), "validation-required")

        self.record("validation-passed")
        self.assertEqual(self.publish("gh")["status"], "draft-pr-created")

    def test_never_validated_test_is_rejected(self) -> None:
        self.git("config", "opencode.platform", "github")
        for log in self.repo.glob(".git/worktrees/*/*.jsonl"):
            log.unlink()
        self.assert_nothing_was_published(self.publish("gh"), "validation-required")

    def test_unknown_host_fails_before_commit_and_push(self) -> None:
        result = self.publish("gh", "glab", "az")
        self.assert_nothing_was_published(result)
        self.assertIn("opencode.platform", str(result["message"]))
        self.assertEqual(self.calls(), [])

    def test_missing_cli_fails_before_commit_and_push(self) -> None:
        self.git("config", "opencode.platform", "gitlab")
        result = self.publish()
        self.assert_nothing_was_published(result)
        self.assertIn("glab", str(result["message"]))

    def test_unsupported_platform_setting_is_rejected(self) -> None:
        self.git("config", "opencode.platform", "bitbucket")
        result = self.publish("gh")
        self.assert_nothing_was_published(result)
        self.assertIn("bitbucket", str(result["message"]))


if __name__ == "__main__":
    unittest.main()
