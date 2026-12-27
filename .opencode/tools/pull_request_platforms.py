"""各 Git 平台建立與驗證 Draft PR 的共用介面。

GitHub 使用 gh、GitLab 使用 glab、Azure DevOps 使用 az（azure-devops 擴充）。
登入資訊一律由各平台 CLI 自行管理，這裡不讀取也不傳遞權杖。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit

from java_environment import RunCommand

PLATFORM_CONFIG_KEY = "opencode.platform"
CLI_TIMEOUT_SECONDS = 180
VERIFY_ATTEMPTS = 5
VERIFY_DELAY_SECONDS = 2
AZURE_DESCRIPTION_LIMIT = 4_000
GITHUB_DESCRIPTION_LIMIT = 65_536
AZURE_TRUNCATION_NOTICE = "\n\n（內容超過 Azure DevOps 的 4000 字元上限，其餘已省略）"


class PlatformError(RuntimeError):
    """可安全回傳給代理的平台設定或 CLI 錯誤。"""


def run_process(
    command: list[str], *, cwd: Path, timeout: int, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
            check=False,
        )
    except FileNotFoundError as error:
        raise PlatformError(f"找不到必要指令：{command[0]}") from error
    except subprocess.TimeoutExpired as error:
        raise PlatformError(f"指令逾時：{' '.join(command[:3])}") from error


class PullRequestPublisher(ABC):
    name: str
    executable: str
    # 平台的描述長度上限（UTF-16 單位）；None 表示不需要顧慮。
    description_limit: int | None = None

    def __init__(self, run: RunCommand = run_process) -> None:
        self._run = run

    @abstractmethod
    def create_draft(
        self, *, worktree: Path, base: str, head: str, title: str, body: str
    ) -> str:
        """建立 Draft PR 並回傳網址。"""

    @abstractmethod
    def _pull_request(self, *, worktree: Path, url: str) -> tuple[bool, str | None]:
        """回傳是否為 Draft，以及平台目前記錄的來源提交 SHA。"""

    def check_ready(self, worktree: Path) -> None:
        """在提交與推送之前確認 CLI 可用，避免留下沒有 PR 的遠端分支。"""
        if shutil.which(self.executable) is None:
            raise PlatformError(f"找不到必要指令：{self.executable}")

    def verify(self, *, worktree: Path, url: str, expected_sha: str) -> dict[str, Any]:
        """驗證 PR 是 Draft，而且來源提交與本機一致。"""
        for attempt in range(VERIFY_ATTEMPTS):
            is_draft, head_sha = self._pull_request(worktree=worktree, url=url)
            if not is_draft:
                raise PlatformError("建立的 PR 不是 Draft")
            if head_sha:
                break
            # 平台可能在 PR 建立後才非同步填入來源提交。
            if attempt + 1 < VERIFY_ATTEMPTS:
                time.sleep(VERIFY_DELAY_SECONDS)
        if head_sha != expected_sha:
            raise PlatformError("Draft PR 的提交 SHA 與本機不一致")
        return {"url": url, "isDraft": True, "headRefOid": head_sha}

    def _output(
        self,
        command: list[str],
        *,
        worktree: Path,
        message: str,
        env: dict[str, str] | None = None,
    ) -> str:
        result = self._run(
            command,
            cwd=worktree,
            timeout=CLI_TIMEOUT_SECONDS,
            env={**os.environ, "NO_COLOR": "1", **(env or {})},
        )
        if result.returncode != 0:
            detail = (result.stdout + result.stderr).strip()[-4_000:]
            raise PlatformError(message + (f"：{detail}" if detail else ""))
        return result.stdout.strip()

    def _json(
        self, command: list[str], *, worktree: Path, message: str, env: dict[str, str] | None = None
    ) -> dict[str, Any]:
        output = self._output(command, worktree=worktree, message=message, env=env)
        try:
            value: dict[str, Any] = json.loads(output)
        except json.JSONDecodeError as error:
            raise PlatformError(f"{message}：{self.executable} 沒有回傳有效 JSON") from error
        return value


def last_url(output: str, message: str) -> str:
    urls: list[str] = re.findall(r"https?://[^\s]+", output)
    if not urls:
        raise PlatformError(message)
    return urls[-1].rstrip(".,)")


def graphql_blocked(error: PlatformError) -> bool:
    """Claude Code 雲端只開放 GitHub 的 REST API，`gh pr` 使用的 GraphQL 會回 403。"""
    return "HTTP 403" in str(error) and "GraphQL" in str(error)


class GitHubPublisher(PullRequestPublisher):
    name = "github"
    executable = "gh"
    description_limit = GITHUB_DESCRIPTION_LIMIT
    _env = {"GH_PROMPT_DISABLED": "1", "GH_PAGER": "cat"}

    def create_draft(
        self, *, worktree: Path, base: str, head: str, title: str, body: str
    ) -> str:
        message = "無法建立 GitHub Draft PR"
        try:
            output = self._output(
                [
                    "gh", "pr", "create", "--draft",
                    "--base", base,
                    "--head", head,
                    "--title", title,
                    "--body", body,
                ],
                worktree=worktree,
                env=self._env,
                message=message,
            )
        except PlatformError as error:
            if not graphql_blocked(error):
                raise
            output = self._output(
                [
                    "gh", "api", "repos/{owner}/{repo}/pulls",
                    "-F", "draft=true",
                    "-f", f"base={base}",
                    "-f", f"head={head}",
                    "-f", f"title={title}",
                    "-f", f"body={body}",
                    "--jq", ".html_url",
                ],
                worktree=worktree,
                env=self._env,
                message=message,
            )
        return last_url(output, "GitHub 沒有回傳 PR 網址")

    def _pull_request(self, *, worktree: Path, url: str) -> tuple[bool, str | None]:
        message = "無法驗證 GitHub Draft PR"
        try:
            value = self._json(
                ["gh", "pr", "view", url, "--json", "url,isDraft,headRefOid"],
                worktree=worktree,
                env=self._env,
                message=message,
            )
        except PlatformError as error:
            if not graphql_blocked(error):
                raise
            value = self._json(
                [
                    "gh", "api", f"repos/{{owner}}/{{repo}}/pulls/{url.rsplit('/', 1)[-1]}",
                    "--jq", "{isDraft: .draft, headRefOid: .head.sha}",
                ],
                worktree=worktree,
                env=self._env,
                message=message,
            )
        return value.get("isDraft") is True, value.get("headRefOid")


class GitLabPublisher(PullRequestPublisher):
    name = "gitlab"
    executable = "glab"
    _env = {"NO_PROMPT": "1", "GLAB_CHECK_UPDATE": "false"}

    def create_draft(
        self, *, worktree: Path, base: str, head: str, title: str, body: str
    ) -> str:
        output = self._output(
            [
                "glab", "mr", "create", "--draft", "--yes",
                "--target-branch", base,
                "--source-branch", head,
                "--title", title,
                "--description", body,
            ],
            worktree=worktree,
            env=self._env,
            message="無法建立 GitLab Draft MR",
        )
        return last_url(output, "glab mr create 沒有回傳 MR URL")

    def _pull_request(self, *, worktree: Path, url: str) -> tuple[bool, str | None]:
        value = self._json(
            ["glab", "mr", "view", url, "--output", "json"],
            worktree=worktree,
            env=self._env,
            message="無法驗證 GitLab Draft MR",
        )
        return value.get("draft") is True, value.get("sha")


@dataclass(frozen=True)
class AzureRepository:
    organization: str
    project: str
    repository: str

    @property
    def organization_url(self) -> str:
        return f"https://dev.azure.com/{quote(self.organization)}"

    def pull_request_url(self, number: int) -> str:
        return (
            f"{self.organization_url}/{quote(self.project)}/_git/"
            f"{quote(self.repository)}/pullrequest/{number}"
        )


class AzureDevOpsPublisher(PullRequestPublisher):
    name = "azure-devops"
    executable = "az"
    description_limit = AZURE_DESCRIPTION_LIMIT

    def __init__(self, repository: AzureRepository, run: RunCommand = run_process) -> None:
        super().__init__(run)
        self._repository = repository

    def check_ready(self, worktree: Path) -> None:
        super().check_ready(worktree)
        self._output(
            ["az", "extension", "show", "--name", "azure-devops", "--output", "json"],
            worktree=worktree,
            message="az 缺少 azure-devops 擴充，請先執行 az extension add --name azure-devops",
        )

    def create_draft(
        self, *, worktree: Path, base: str, head: str, title: str, body: str
    ) -> str:
        # 用「--選項=值」傳遞，避免以「-」開頭的 Markdown 被當成另一個選項。
        value = self._json(
            [
                "az", "repos", "pr", "create",
                "--draft", "true",
                "--detect", "false",
                f"--organization={self._repository.organization_url}",
                f"--project={self._repository.project}",
                f"--repository={self._repository.repository}",
                f"--target-branch={base}",
                f"--source-branch={head}",
                f"--title={title}",
                f"--description={azure_description(body)}",
                "--only-show-errors",
                "--output", "json",
            ],
            worktree=worktree,
            message="無法建立 Azure DevOps Draft PR",
        )
        number = value.get("pullRequestId")
        if not isinstance(number, int):
            raise PlatformError("az repos pr create 沒有回傳 PR 編號")
        return self._repository.pull_request_url(number)

    def _pull_request(self, *, worktree: Path, url: str) -> tuple[bool, str | None]:
        value = self._json(
            [
                "az", "repos", "pr", "show",
                "--id", url.rsplit("/", 1)[-1],
                "--detect", "false",
                f"--organization={self._repository.organization_url}",
                "--only-show-errors",
                "--output", "json",
            ],
            worktree=worktree,
            message="無法驗證 Azure DevOps Draft PR",
        )
        commit = value.get("lastMergeSourceCommit") or {}
        return value.get("isDraft") is True, commit.get("commitId")


def description_length(body: str) -> int:
    return len(body.encode("utf-16-le")) // 2


def azure_description(body: str) -> str:
    """Azure DevOps 以 UTF-16 單位計算描述長度。"""
    encoded = body.encode("utf-16-le")
    if description_length(body) <= AZURE_DESCRIPTION_LIMIT:
        return body
    keep = AZURE_DESCRIPTION_LIMIT - len(AZURE_TRUNCATION_NOTICE)
    return encoded[: keep * 2].decode("utf-16-le", errors="ignore") + AZURE_TRUNCATION_NOTICE


def split_remote(url: str) -> tuple[str, str]:
    """把 HTTPS、ssh:// 與 scp 形式的 remote 拆成主機與路徑。"""
    if "://" in url:
        parts = urlsplit(url)
        return (parts.hostname or "").lower(), parts.path.strip("/")
    match = re.fullmatch(r"(?:[^@/]+@)?([^:/]+):(.+)", url)
    return (match[1].lower(), match[2].strip("/")) if match else ("", url)


def platform_from_host(host: str) -> str | None:
    if host in ("dev.azure.com", "ssh.dev.azure.com") or host.endswith(
        ".visualstudio.com"
    ):
        return "azure-devops"
    words = re.split(r"[.-]", host)
    matches = [name for name in ("github", "gitlab") if name in words]
    return matches[0] if len(matches) == 1 else None


def parse_azure_repository(host: str, path: str) -> AzureRepository:
    parts = [unquote(part) for part in path.split("/")]
    if host in ("ssh.dev.azure.com", "vs-ssh.visualstudio.com"):
        if len(parts) == 4 and parts[0] == "v3":
            return AzureRepository(*parts[1:])
    else:
        if host.endswith(".visualstudio.com"):
            parts = [host.removesuffix(".visualstudio.com"), *parts]
            if len(parts) > 1 and parts[1].lower() == "defaultcollection":
                del parts[1]
        if host != "dev.azure.com" and not host.endswith(".visualstudio.com"):
            raise PlatformError(
                "Azure DevOps 只支援雲端版（dev.azure.com、visualstudio.com），"
                "不支援自架的 Azure DevOps Server"
            )
        # 專案與儲存庫同名時，網址會省略專案。
        if len(parts) == 3 and parts[1] == "_git":
            return AzureRepository(parts[0], parts[2], parts[2])
        if len(parts) == 4 and parts[2] == "_git":
            return AzureRepository(parts[0], parts[1], parts[3])
    raise PlatformError("無法從 Azure DevOps remote 網址解析組織、專案與儲存庫")


def select_publisher(
    repo: Path, remote: str, platform: str = "auto", run: RunCommand = run_process
) -> PullRequestPublisher:
    """依明確指定、Git 設定、remote 主機的順序決定平台。"""

    def git(*arguments: str) -> str:
        result = run(["git", "-C", str(repo), *arguments], cwd=repo, timeout=30, env=None)
        return result.stdout.strip() if result.returncode == 0 else ""

    url = git("remote", "get-url", "--push", remote)
    if not url:
        raise PlatformError(f"無法讀取 remote {remote} 的網址")
    host, path = split_remote(url)
    if platform == "auto":
        platform = git("config", "--get", PLATFORM_CONFIG_KEY) or "auto"
    if platform == "auto":
        platform = platform_from_host(host) or "auto"

    if platform == "github":
        return GitHubPublisher(run)
    if platform == "gitlab":
        return GitLabPublisher(run)
    if platform == "azure-devops":
        return AzureDevOpsPublisher(parse_azure_repository(host, path), run)
    if platform != "auto":
        raise PlatformError(
            f"不支援的平台：{platform}（可用 github、gitlab、azure-devops）"
        )
    raise PlatformError(
        f"無法從 remote 主機 {host or '（無）'} 判斷 Git 平台，請先執行 "
        f"git config {PLATFORM_CONFIG_KEY} <github|gitlab|azure-devops>"
    )
