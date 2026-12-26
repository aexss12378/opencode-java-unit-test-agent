from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

from pull_request_platforms import (
    AzureDevOpsPublisher,
    AzureRepository,
    GitHubPublisher,
    GitLabPublisher,
    PlatformError,
    PullRequestPublisher,
)

SHA = "a" * 40


def github(draft: bool, sha: str | None) -> dict[str, object]:
    return {"isDraft": draft, "headRefOid": sha}


def gitlab(draft: bool, sha: str | None) -> dict[str, object]:
    return {"draft": draft, "sha": sha}


def azure(draft: bool, sha: str | None) -> dict[str, object]:
    return {
        "isDraft": draft,
        "lastMergeSourceCommit": {"commitId": sha} if sha else None,
    }


class PullRequestVerificationTest(unittest.TestCase):
    def cases(self):
        repository = AzureRepository("org", "project", "app")
        yield GitHubPublisher, github
        yield GitLabPublisher, gitlab
        yield lambda run: AzureDevOpsPublisher(repository, run), azure

    def verify(self, factory, *responses: dict[str, object]) -> dict[str, object]:
        remaining = list(responses)

        def run(command, **_):
            value = remaining.pop(0) if len(remaining) > 1 else remaining[0]
            return subprocess.CompletedProcess(command, 0, json.dumps(value), "")

        publisher: PullRequestPublisher = factory(run)
        with patch("pull_request_platforms.time.sleep"):
            return publisher.verify(
                worktree=Path("."), url="https://example.com/x/7", expected_sha=SHA
            )

    def test_accepts_matching_draft_even_when_sha_arrives_late(self) -> None:
        for factory, response in self.cases():
            with self.subTest(response=response.__name__):
                result = self.verify(factory, response(True, None), response(True, SHA))
                self.assertTrue(result["isDraft"])

    def test_rejects_ready_wrong_or_missing_commit(self) -> None:
        for factory, response in self.cases():
            for draft, sha, message in (
                (False, SHA, "不是 Draft"),
                (True, "b" * 40, "SHA"),
                (True, None, "SHA"),
            ):
                with self.subTest(response=response.__name__, draft=draft, sha=sha):
                    with self.assertRaisesRegex(PlatformError, message):
                        self.verify(factory, response(draft, sha))


if __name__ == "__main__":
    unittest.main()
