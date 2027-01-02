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

from unit_test_fixtures import (
    account_for_specs,
    inventory_item,
    plan_classes,
    save_inventory,
    skip_probe,
    workspace_targets,
)
from plan_unit_tests import plan_tests
from submit_unit_test import declaration_line, publish_target
from unit_test_groups import group_by_feature
from unit_test_plan import (
    BLOCKED,
    DONE,
    PENDING,
    classify,
    read_inventory,
    read_plan,
    unpublished_runs,
)
from unit_test_marks import CHINESE, ENGLISH, mark_tests
from unit_test_pr_body import ClassReport, plain, pull_request_body
from unit_test_survivors import split_confirmed
from unit_test_worktree import (
    append_validation,
    brief_file,
    content_hash,
    submission_file,
    write_record,
)
from validate_unit_test import RequestError
from pull_request_platforms import (
    AZURE_DESCRIPTION_LIMIT,
    AzureRepository,
    PlatformError,
    azure_description,
    description_length,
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


# 模擬 Maven：依測試檔裡的標記決定放在一起時的結果，並寫出 Surefire 報告。
FAKE_MAVEN = """#!{python}
import pathlib, sys
for argument in sys.argv:
    # 查詢專案的 Java 版本：回傳沒有宣告版本的 effective POM。
    if argument.startswith("-Doutput="):
        pathlib.Path(argument.removeprefix("-Doutput=")).write_text("<project/>")
        sys.exit()
names = next(a for a in sys.argv if a.startswith("-Dtest=")).removeprefix("-Dtest=").split(",")
with open({log!r}, "a") as stream:
    stream.write(",".join(names) + "\\n")
sources = {{n: pathlib.Path("src/test/java", *n.split(".")).with_suffix(".java") for n in names}}
broken = [n for n in names if "COMPILE_ERROR" in sources[n].read_text()]
for n in broken:
    print(f"[ERROR] /x/{{sources[n]}}:[3,1] duplicate class: Helper")
if broken:
    sys.exit(1)
reports = pathlib.Path("target/surefire-reports")
reports.mkdir(parents=True)
code = 0
for n in names:
    failed = "FAILS_TOGETHER" in sources[n].read_text() and len(names) > 1
    code = code or int(failed)
    detail = '<failure message="expected 1 but was 2"/>' if failed else ""
    (reports / f"TEST-{{n}}.xml").write_text(
        f'<testsuite><testcase classname="{{n}}" name="works">{{detail}}</testcase></testsuite>'
    )
sys.exit(code)
"""


class SubmitAndPublishTest(unittest.TestCase):
    """用真的 Git 儲存庫跑提交與發布工具，只替換 Maven 與平台 CLI。"""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repo = self.root / "repo"
        self.bare = self.root / "remote.git"
        self.log = self.root / "cli.log"
        self.maven_log = self.root / "maven.log"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.command("git", "init", "-q", "--bare", "-b", "main", str(self.bare))
        self.command("git", "init", "-q", "-b", "main", str(self.repo))
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "opencode.platform", "github")
        self.write(".gitignore", "unit-test-worktrees/\ntarget/\n")
        self.write("docs/rules.md", "金額上限 500\n第二行\n")
        self.write("pom.xml", "<project><modelVersion>4.0.0</modelVersion></project>\n")
        self.write(
            "mvnw", FAKE_MAVEN.format(python=sys.executable, log=str(self.maven_log))
        )
        (self.repo / "mvnw").chmod(0o755)
        for name in ("order.OrderPolicy", "order.dao.OrderDao", "checkout.Checkout", "App"):
            self.write(f"src/main/java/shop/{name.replace('.', '/')}.java", "class X { void run() {} }\n")
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")
        skip_probe(self.repo)
        self.git("remote", "add", "origin", str(self.bare))
        self.git("push", "-qu", "origin", "main")

    def write(self, path: str, content: str) -> None:
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")

    def command(self, *arguments: str) -> str:
        return subprocess.run(
            arguments, cwd=self.root, text=True, capture_output=True, check=True
        ).stdout.strip()

    def git(self, *arguments: str) -> str:
        return self.command("git", "-C", str(self.repo), *arguments)

    def tool(self, script: str, data: dict, *installed: str, **environment: str) -> dict:
        for name in installed:
            executable = self.bin / name
            executable.write_text(FAKE_CLI.format(python=sys.executable))
            executable.chmod(0o755)
        # PATH 只放假 CLI 與 git，確保不會呼叫到真的平台 CLI。
        git = self.bin / "git"
        if not git.exists():
            git.symlink_to(self.command("which", "git"))
        result = subprocess.run(
            [sys.executable, str(TOOLS / script), "--repo", str(self.repo)],
            input=json.dumps(data),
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

    def prepare(self, *classes: str, plan: bool = True) -> None:
        if plan:
            plan_classes(self.repo, *classes)
        request = workspace_targets(*classes)
        request["unused_specs"] = account_for_specs(self.repo, request["targets"])
        result = self.tool("prepare_unit_test_workspaces.py", request)
        self.run_id = result["run_id"]
        self.worktrees = {
            item["target_class"]: item["worktree"] for item in result["worktrees"]
        }

    def candidate(self, name: str) -> Path:
        return self.repo / self.worktrees[name] / f"src/test/java/{name.replace('.', '/')}Test.java"

    def validated(self, name: str, status: str = "validation-passed", content: str = "") -> None:
        """寫出測試檔、Surefire 報告與驗證紀錄，等同跑完一次驗證工具。"""
        file = self.candidate(name)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f"class {name.rsplit('.', 1)[-1]}Test {{ /* {content} */ }}\n")
        reports = self.repo / self.worktrees[name] / "target/surefire-reports"
        reports.mkdir(parents=True, exist_ok=True)
        (reports / "TEST-x.xml").write_text(
            f'<testsuite><testcase classname="{name}Test" name="works"/></testsuite>'
        )
        self.record(name, status)

    def record(self, name: str, status: str, **extra: object) -> None:
        append_validation(
            self.repo / self.worktrees[name],
            {
                "status": status,
                "target_class": name,
                "test_sha256": content_hash(self.candidate(name)),
                "expected": {},
                "rule_issues": [],
                "mutation": {"total": 9, "detected": 9, "survived": 0},
                "rule_tests": {},
                **extra,
            },
        )

    def submit(self, name: str, **changes: object) -> dict:
        return self.tool(
            "submit_unit_test.py",
            {
                "target_class": name,
                "worktree": self.worktrees[name],
                "outcome": "passed",
                "decisions": [],
                "rules": [
                    {"rule": "上限 500 元", "spec": "docs/rules.md:1", "tests": ["works"]}
                ],
                "assumptions": [],
                "untested": [],
                **changes,
            },
        )

    def passed(self, name: str, content: str = "") -> None:
        self.validated(name, content=content)
        result = self.submit(name)
        self.assertEqual(result["status"], "test-committed", result)

    def publish(self, *installed: str, **environment: str) -> dict:
        return self.tool(
            "publish_unit_test.py", {"run_id": self.run_id}, *installed, **environment
        )

    def calls(self) -> list[list[str]]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text("utf-8").splitlines()]

    def bodies(self) -> list[str]:
        return [call[call.index("--body") + 1] for call in self.calls()]

    def remote_branches(self) -> list[str]:
        return self.command(
            "git", "-C", str(self.bare), "for-each-ref", "--format=%(refname:short)"
        ).splitlines()

    def assert_nothing_was_published(self) -> None:
        self.assertEqual(self.remote_branches(), ["main"])
        self.assertEqual(self.git("branch", "--list", "opencode/*"), "")

    def test_cloud_branch_without_upstream_targets_its_source_branch(self) -> None:
        # 雲端對話：工作分支沒有 upstream，但可能已經推送過。
        self.git("switch", "-q", "--no-track", "-c", "claude/work")
        self.assertEqual(publish_target(self.repo), ("origin", "main"))
        self.git("push", "-q", "origin", "claude/work")
        self.assertEqual(publish_target(self.repo), ("origin", "main"))
        # 有多個分支指向同一個提交時，用遠端的預設分支。
        self.git("push", "-q", "origin", "HEAD:refs/heads/release")
        self.assertEqual(publish_target(self.repo), ("origin", "main"))
        self.git("commit", "-q", "--allow-empty", "-m", "next")
        self.git("push", "-q", "origin", "HEAD:refs/heads/release", "HEAD:refs/heads/hotfix")
        with self.assertRaisesRegex(RequestError, "多個遠端分支.*hotfix、release"):
            publish_target(self.repo)

        self.git("branch", "-q", "--set-upstream-to", "origin/release")
        self.assertEqual(publish_target(self.repo), ("origin", "release"))

    def test_unpublishable_branch_stops_before_any_test_is_written(self) -> None:
        self.git("switch", "-q", "--no-track", "-c", "claude/work")
        self.git("commit", "-q", "--allow-empty", "-m", "local only")
        plan_classes(self.repo, "shop.order.OrderPolicy")
        request = workspace_targets("shop.order.OrderPolicy")
        request["unused_specs"] = account_for_specs(self.repo, request["targets"])
        result = self.tool("prepare_unit_test_workspaces.py", request)
        self.assertEqual(result["status"], "preparation-failed")
        self.assertIn("沒推送的提交", result["message"])
        self.assertFalse((self.repo / "unit-test-worktrees").exists())

    def test_pull_request_from_branch_without_upstream(self) -> None:
        self.git("switch", "-q", "--no-track", "-c", "claude/work")
        self.prepare("shop.order.OrderPolicy")
        self.validated("shop.order.OrderPolicy")
        self.submit("shop.order.OrderPolicy")
        result = self.publish("gh")
        self.assertEqual(result["pull_requests"][0]["status"], "draft-pr-created", result)
        create = next(call for call in self.calls() if "--base" in call)
        self.assertEqual(create[create.index("--base") + 1], "main")

    def test_classes_of_one_feature_share_one_pull_request(self) -> None:
        self.prepare("shop.order.OrderPolicy", "shop.order.dao.OrderDao", "shop.checkout.Checkout")
        for name in self.worktrees:
            self.passed(name)
        self.assert_nothing_was_published()

        result = self.publish("gh")

        self.assertEqual(result["status"], "draft-prs-created", result)
        checkout, order = result["pull_requests"]
        self.assertEqual(checkout["classes"], ["shop.checkout.Checkout"])
        self.assertEqual(
            order["classes"], ["shop.order.OrderPolicy", "shop.order.dao.OrderDao"]
        )
        self.assertIn(order["branch"], self.remote_branches())
        # 一個類別一個 commit，而且整組放在一起重跑過。
        self.assertEqual(
            self.git("log", "--format=%s", f"main..{order['branch']}").splitlines(),
            ["新增 shop.order.dao.OrderDao 單元測試", "新增 shop.order.OrderPolicy 單元測試"],
        )
        self.assertIn(
            "shop.order.OrderPolicyTest,shop.order.dao.OrderDaoTest",
            self.maven_log.read_text().splitlines(),
        )
        for call in self.calls():
            self.assertIn("--draft", call)
            self.assertIn("main", call)

    def test_each_platform_creates_a_draft_after_pushing(self) -> None:
        for platform, cli, url in (
            ("github", "gh", "https://github.com/team/app/pull/3"),
            ("gitlab", "glab", "https://git.example.com/team/app/-/merge_requests/7"),
        ):
            with self.subTest(platform=platform):
                self.setUp()
                self.git("config", "opencode.platform", platform)
                self.prepare("shop.checkout.Checkout")
                self.passed("shop.checkout.Checkout")
                result = self.publish(cli)
                self.assertEqual(result["platform"], platform, result)
                (pull_request,) = result["pull_requests"]
                self.assertEqual(pull_request["pr_url"], url)
                (call,) = self.calls()
                self.assertEqual(call[0], cli)
                self.assertIn(pull_request["branch"], call)
                self.assertIn(pull_request["branch"], self.remote_branches())

    def test_azure_creates_a_draft_in_the_repository_of_the_remote(self) -> None:
        self.prepare("shop.checkout.Checkout")
        self.passed("shop.checkout.Checkout")
        self.git("config", "--unset", "opencode.platform")
        # 推送仍走本機 bare repo，只有讀取到的 remote 網址是 Azure DevOps。
        url = "https://dev.azure.com/org/project/_git/app"
        wrapper = self.bin / "git"
        wrapper.unlink()
        real_git = self.command("which", "git")
        wrapper.write_text(
            "#!/bin/sh\n"
            f'case "$*" in *"remote get-url"*) echo {url};; '
            f'*) exec {real_git} "$@";; esac\n'
        )
        wrapper.chmod(0o755)
        result = self.publish("az")
        self.assertEqual(result["platform"], "azure-devops", result)
        self.assertEqual(result["pull_requests"][0]["pr_url"], f"{url}/pullrequest/42")
        create = self.calls()[-1]
        self.assertEqual(create[create.index("--draft") + 1], "true")
        self.assertIn("--organization=https://dev.azure.com/org", create)
        self.assertIn("--project=project", create)
        self.assertIn("--repository=app", create)

    def test_failed_classes_are_listed_without_blocking_the_others(self) -> None:
        self.prepare("shop.order.OrderPolicy", "shop.order.dao.OrderDao", "shop.checkout.Checkout")
        self.passed("shop.order.OrderPolicy")
        self.validated("shop.order.dao.OrderDao", "test-failed")
        decision = {"summary": "規格與程式取位不同，以哪個為準？", "locations": ["docs/rules.md:1"]}
        for name in ("shop.order.dao.OrderDao", "shop.checkout.Checkout"):
            result = self.submit(
                name, outcome="blocked", blocked_reason="規格衝突", rules=[], decisions=[decision]
            )
            self.assertEqual(result["status"], "blocked-recorded", result)

        result = self.publish("gh")

        (pull_request,) = result["pull_requests"]
        self.assertEqual(pull_request["classes"], ["shop.order.OrderPolicy"])
        self.assertEqual(
            {item["target_class"] for item in result["not_included"]},
            {"shop.order.dao.OrderDao", "shop.checkout.Checkout"},
        )
        (body,) = self.bodies()
        self.assertIn("**OrderDao**（沒有收進這個 PR）：規格與程式取位不同", body)
        self.assertIn("規格衝突（驗證 1 次，最後結果：測試失敗）", body)
        # checkout 沒有 PR，問題要由協調代理轉告。
        self.assertEqual(
            [item["target_class"] for item in result["decisions_without_pr"]],
            ["shop.checkout.Checkout"],
        )

    def test_class_that_breaks_the_group_is_removed(self) -> None:
        for marker, reason in (
            ("FAILS_TOGETHER", "expected 1 but was 2"),
            ("COMPILE_ERROR", "duplicate class: Helper"),
        ):
            with self.subTest(marker=marker):
                self.setUp()
                self.prepare("shop.order.OrderPolicy", "shop.order.dao.OrderDao")
                self.passed("shop.order.OrderPolicy")
                self.passed("shop.order.dao.OrderDao", marker)
                result = self.publish("gh")
                (pull_request,) = result["pull_requests"]
                self.assertEqual(pull_request["classes"], ["shop.order.OrderPolicy"], result)
                self.assertIn(reason, result["not_included"][0]["reason"])
                self.assertEqual(
                    self.git("log", "--format=%s", f"main..{pull_request['branch']}"),
                    "新增 shop.order.OrderPolicy 單元測試",
                )
                self.assertEqual(len(self.maven_log.read_text().splitlines()), 2)

    def test_group_without_any_working_class_leaves_no_branch(self) -> None:
        self.prepare("shop.checkout.Checkout")
        self.passed("shop.checkout.Checkout", "COMPILE_ERROR")
        result = self.publish("gh")
        self.assertEqual(result["status"], "publication-incomplete")
        self.assertEqual(result["pull_requests"][0]["status"], "no-class-left")
        self.assert_nothing_was_published()
        self.assertEqual(self.calls(), [])

    def test_large_feature_is_split_by_the_configured_limit(self) -> None:
        self.prepare("shop.order.OrderPolicy", "shop.order.dao.OrderDao")
        for name in self.worktrees:
            self.passed(name)
        result = self.publish("gh", UNIT_TEST_MAX_CLASSES_PER_PR="1")
        self.assertEqual(
            [item["feature"] for item in result["pull_requests"]], ["order（1/2）", "order（2/2）"]
        )
        self.assertEqual(len(set(self.remote_branches())), 3)

        self.assertEqual(
            self.publish("gh", UNIT_TEST_MAX_CLASSES_PER_PR="0")["status"], "publication-failed"
        )

    def test_repeated_publish_does_not_duplicate_pull_requests(self) -> None:
        self.prepare("shop.checkout.Checkout")
        self.passed("shop.checkout.Checkout")
        self.publish("gh")
        self.assertEqual(self.publish("gh")["status"], "nothing-to-publish")
        self.assertEqual(len(self.calls()), 1)

    def test_only_the_latest_validated_content_can_be_submitted(self) -> None:
        name = "shop.checkout.Checkout"
        self.prepare(name)
        self.assertEqual(self.submit(name)["status"], "validation-required")

        self.validated(name, "mutation-survived")
        self.assertEqual(self.submit(name)["status"], "validation-required")

        self.validated(name)
        self.candidate(name).write_text("class CheckoutTest { int changed; }\n")
        self.assertEqual(self.submit(name)["status"], "validation-required")

        self.record(name, "validation-passed")
        self.record("shop.checkout.Checkout", "validation-passed", target_class="shop.Other")
        self.assertEqual(self.submit(name)["status"], "test-committed")
        self.assertEqual(self.submit(name)["status"], "submission-failed")

    def test_publish_checks_the_validation_and_commit_again(self) -> None:
        name = "shop.checkout.Checkout"
        self.prepare(name)
        self.passed(name)
        self.record(name, "test-failed")
        result = self.publish("gh")
        self.assertIn("最新一次驗證沒有通過", result["not_included"][0]["reason"])

        self.record(name, "validation-passed")
        worktree = self.repo / self.worktrees[name]
        (worktree / "pom.xml").write_text("<project/>\n")
        self.git("-C", str(worktree), "commit", "-qa", "--amend", "--no-edit")
        file = submission_file(worktree)
        record = json.loads(file.read_text("utf-8"))
        record["commit_sha"] = self.git("-C", str(worktree), "rev-parse", "HEAD")
        file.write_text(json.dumps(record))
        result = self.publish("gh")
        self.assertIn("不是只有這個類別的測試檔", result["not_included"][0]["reason"])
        self.assert_nothing_was_published()

    def test_report_must_match_real_files_and_executed_tests(self) -> None:
        name = "shop.checkout.Checkout"
        self.prepare(name)
        self.validated(name)
        rule = {"rule": "r", "spec": "docs/rules.md:1", "tests": ["works"]}
        app = "src/main/java/shop/App.java"
        code = {"behavior": "b", "tests": ["works"]}
        for changes, expected in (
            ({"rules": []}, "沒有列在 rules 或 assumptions：works"),
            ({"rules": [{**rule, "tests": ["works", "imagined"]}]}, "沒有執行過這個測試方法：imagined"),
            ({"rules": [{**rule, "spec": "docs/none.md:1"}]}, "找不到檔案"),
            ({"rules": [{**rule, "spec": "docs/rules.md:3"}]}, "行號超出範圍"),
            ({"rules": [{**rule, "spec": "docs/../../../README:1"}]}, "找不到檔案"),
            ({"rules": [{**rule, "spec": "src/main/java/shop/App.java#X"}]}, "請改放 assumptions"),
            ({"rules": [], "assumptions": [{**code, "code": f"{app}:1"}]}, "不要填行號"),
            ({"rules": [], "assumptions": [{**code, "code": f"{app}#none"}]}, "沒有這個名稱"),
            ({"outcome": "blocked"}, "blocked_reason"),
        ):
            with self.subTest(expected=expected):
                result = self.submit(name, **changes)
                self.assertEqual(result["status"], "invalid-report", result)
                self.assertIn(expected, "\n".join(result["problems"]))
        self.assertEqual(self.submit(name)["status"], "test-committed")

    def test_brief_rules_are_filled_in_from_validated_tests(self) -> None:
        name = "shop.order.OrderPolicy"
        self.prepare(name)
        worktree = self.repo / self.worktrees[name]
        write_record(
            brief_file(worktree),
            {
                "rules": [
                    {"id": "R-01", "rule": "上限 500", "source": "docs/rules.md:1", "basis": "spec"},
                    {
                        "id": "R-02",
                        "rule": "找不到時回傳空值",
                        "source": "src/main/java/shop/order/OrderPolicy.java#X",
                        "basis": "code",
                    },
                    {"id": "R-03", "rule": "沒測到", "source": "docs/rules.md:2", "basis": "spec"},
                ]
            },
        )
        self.validated(name)
        issue = {"rule_id": "R-03", "kind": "incorrect", "reason": "規格第二行沒有這條", "rule": "沒測到"}
        self.record(
            name,
            "validation-passed",
            rule_tests={"R-01": ["works"], "R-02": ["works"]},
            rule_issues=[issue],
        )
        code = "src/main/java/shop/order/OrderPolicy.java#X"
        repeated = {
            "rules": [{"rule": "最多 500", "spec": "docs/rules.md:1", "tests": ["works"]}],
            "assumptions": [{"behavior": "沒有資料就回傳空值", "code": code, "tests": ["works"]}],
        }
        self.assertEqual(self.submit(name, **repeated)["status"], "test-committed")
        submission = json.loads(submission_file(worktree).read_text("utf-8"))
        self.assertEqual(
            submission["rules"], [{"rule": "上限 500", "spec": "docs/rules.md:1", "tests": ["works"]}]
        )
        self.assertEqual([x["behavior"] for x in submission["assumptions"]], ["找不到時回傳空值"])
        self.assertEqual(submission["assumptions"][0]["code"], "src/main/java/shop/order/OrderPolicy.java:1")
        result = self.publish("gh")
        self.assertEqual(result["rule_issues"], [{"target_class": name, **issue}])
        self.assertIn("AI 認為有誤", self.bodies()[0])

    def test_inferred_tests_are_marked_only_in_the_published_commit(self) -> None:
        for encoding, marks in (("UTF-8", CHINESE), ("Big5", ENGLISH)):
            with self.subTest(encoding=encoding):
                self.setUp()
                self.write(
                    "pom.xml",
                    "<project><properties><project.build.sourceEncoding>"
                    f"{encoding}</project.build.sourceEncoding></properties></project>\n",
                )
                self.write(
                    "mvnw",
                    (self.repo / "mvnw").read_text("utf-8").replace(
                        '"<project/>"', 'pathlib.Path("pom.xml").read_text()'
                    ),
                )
                self.git("commit", "-qam", "encoding")
                self.git("push", "-q")
                skip_probe(self.repo)
                name = "shop.checkout.Checkout"
                self.prepare(name)
                self.validated(name)
                file = self.candidate(name)
                file.write_text("class CheckoutTest {\n    @Test\n    void works() {}\n}\n")
                self.record(name, "validation-passed")
                inferred = {
                    "behavior": "空車可以結帳", "code": "src/main/java/shop/checkout/Checkout.java#run",
                    "tests": ["works"],
                }
                result = self.submit(name, rules=[], assumptions=[inferred])
                self.assertEqual(result["status"], "test-committed", result)

                result = self.publish("gh")

                self.assertEqual(result["status"], "draft-prs-created", result)
                branch = result["pull_requests"][0]["branch"]
                path = "src/test/java/shop/checkout/CheckoutTest.java"
                self.assertEqual(
                    self.git("show", f"{branch}:{path}"),
                    f"class CheckoutTest {{\n    {marks.inferred}\n    @Test\n    void works() {{}}\n}}",
                )
                self.assertEqual(self.git("rev-list", "--count", f"main..{branch}"), "1")
                self.assertNotIn("//", file.read_text("utf-8"))
                self.assertIn("工具已在這些測試上方加註解", self.bodies()[0])
                self.assertNotIn("找不到宣告", self.bodies()[0])

    def survivor(self, number: int = 1) -> dict:
        return {
            "id": f"M-{number:02d}", "line": number, "operator": "條件", "hint": "h",
            "original": f"a{number} < b", "mutated": f"a{number} <= b",
        }

    def survived(self, name: str, count: int = 1, content: str = "") -> None:
        self.validated(name, content=content)
        self.record(
            name,
            "mutation-survived",
            mutation={"total": 9, "detected": 9 - count, "survived": count},
            mutation_survivors=[self.survivor(n) for n in range(1, count + 1)],
        )

    def explain(self, *ids: str, kind: str = "no-effect") -> list[dict]:
        return [{"id": name, "kind": kind, "reason": "子代理說改了沒有差別"} for name in ids]

    def review(self, *reviews: dict) -> dict:
        return self.tool(
            "review_unit_test_survivors.py", {"run_id": self.run_id, "reviews": list(reviews)}
        )

    def verdict(self, name: str, number: int = 1, verdict: str = "no-effect", **changes: object) -> dict:
        source = f"src/main/java/{name.replace('.', '/')}.java#run"
        return {
            "target_class": name, "id": f"M-{number:02d}", "verdict": verdict,
            "reason": "呼叫端沒有使用回傳值", "evidence": [source], **changes,
        }

    def test_every_survivor_needs_a_reason_and_a_review_before_publishing(self) -> None:
        name = "shop.checkout.Checkout"
        self.prepare(name)
        self.survived(name, 3)
        for explanations, expected in (
            (self.explain("M-01", "M-02"), "沒抓到的改法還沒有說明：M-03"),
            (self.explain("M-01", "M-02", "M-03", "M-04"), "沒有這個編號：M-04"),
            (self.explain("M-01", "M-02", "M-03", "M-03"), "只能說明一次：M-03"),
        ):
            result = self.submit(name, survivors=explanations)
            self.assertEqual(result["status"], "invalid-report", result)
            self.assertIn(expected, "\n".join(result["problems"]))
        result = self.submit(name, survivors=self.explain("M-01", "M-02", "M-03"))
        self.assertEqual(result["status"], "test-committed", result)

        # 子代理的說明不能放行自己。
        result = self.publish("gh")
        self.assertEqual(result["status"], "survivors-not-reviewed", result)
        self.assertEqual(len(result["pending"]), 3)
        self.assert_nothing_was_published()

        listed = self.review()
        self.assertEqual(listed["status"], "review-required", listed)
        self.assertEqual(listed["pending"][0]["source"], ["1: class X { void run() {} }"])
        conflict = self.verdict(
            name, 2, "spec-conflict", reason="文件兩處的上限不同", evidence=["docs/rules.md:1", "docs/rules.md:2"]
        )
        partial = self.review(self.verdict(name, 1), conflict)
        self.assertEqual([item["id"] for item in partial["pending"]], ["M-03"])
        self.assertEqual(self.publish("gh")["status"], "survivors-not-reviewed")
        self.assertEqual(self.review(self.verdict(name, 3))["status"], "review-complete")

        result = self.publish("gh")
        self.assertEqual(result["status"], "draft-prs-created", result)
        first = self.bodies()[0].split("## 2.")[0]
        decisions, _, no_effect = first.partition("改壞了也沒差")
        self.assertIn("文件兩處的上限不同", decisions)
        self.assertIn("docs/rules.md:2", decisions)
        self.assertNotIn("文件兩處的上限不同", no_effect)
        self.assertEqual(no_effect.count("呼叫端沒有使用回傳值"), 2)
        self.assertNotIn("子代理說", first)
        message = self.git("log", "-1", "--format=%B", result["pull_requests"][0]["branch"])
        self.assertEqual(split_confirmed([self.survivor(n) for n in (1, 2, 3, 4)], message)[1], [self.survivor(4)])

    def test_review_must_point_to_real_evidence(self) -> None:
        name = "shop.checkout.Checkout"
        self.prepare(name)
        self.survived(name)
        self.submit(name, survivors=self.explain("M-01"))
        for changes, expected in (
            ({"evidence": ["docs/rules.md:1"]}, "必須指出讓改法沒有差別的程式"),
            ({"verdict": "spec-conflict"}, "必須包含規格位置"),
            ({"evidence": ["src/main/java/shop/App.java#gone"]}, "沒有這個名稱"),
            ({"id": "M-09"}, "沒有這個待確認的項目"),
        ):
            with self.subTest(expected=expected):
                result = self.review(self.verdict(name, **changes))
                self.assertEqual(result["status"], "invalid-review", result)
                self.assertIn(expected, "\n".join(result["problems"]))
        self.assertEqual(self.review()["status"], "review-required")

    def test_rejected_survivor_goes_back_for_a_new_test(self) -> None:
        name = "shop.checkout.Checkout"
        self.prepare(name)
        write_record(
            brief_file(self.repo / self.worktrees[name]),
            {"target_class": name, "specs": [], "rules": [], "unclear": []},
        )
        self.survived(name)
        found = [
            {"summary": "載入順序會造成初始化失敗", "locations": ["docs/rules.md:1"]},
            {"summary": "反過來比較結果不同", "locations": ["docs/rules.md:2"]},
        ]
        self.submit(name, survivors=self.explain("M-01"), decisions=found)
        result = self.review(self.verdict(name, verdict="rejected", reason="傳入 b 等於 a 就看得出來"))
        self.assertEqual(result["rejected"], [{"target_class": name, "worktree": self.worktrees[name]}])
        self.assertIn("傳入 b 等於 a", self.publish("gh")["not_included"][0]["reason"])
        self.assert_nothing_was_published()

        brief = self.tool(
            "read_unit_test_brief.py",
            {"target_class": name, "worktree": self.worktrees[name], "batch": 1},
        )
        self.assertEqual(brief["returned_survivors"][0]["reason"], "傳入 b 等於 a 就看得出來")
        # 換個說法不算，測試一定要改過並重新驗證。
        result = self.submit(name, survivors=self.explain("M-01"))
        self.assertIn("必須補測試", result["message"])
        self.survived(name, content="補了別的測試")
        # 重做的子代理沒再提的事要留著，重新說明的以新的為準。
        again = [{"summary": "反過來比較不對稱", "locations": ["docs/rules.md:2"]}]
        self.assertEqual(
            self.submit(name, survivors=self.explain("M-01"), decisions=again)["status"], "test-committed"
        )
        # 舊的判斷不能沿用到新的測試。
        self.assertEqual(self.publish("gh")["status"], "survivors-not-reviewed")
        self.review(self.verdict(name))
        self.assertEqual(self.publish("gh")["status"], "draft-prs-created")
        body = self.bodies()[0]
        self.assertIn("載入順序會造成初始化失敗", body)
        self.assertIn("反過來比較不對稱", body)
        self.assertNotIn("反過來比較結果不同", body)

    def test_unusable_platform_fails_before_creating_branches(self) -> None:
        for platform, installed, expected in (
            ("gitlab", (), "glab"),
            ("bitbucket", ("gh",), "bitbucket"),
            ("auto", ("gh", "glab", "az"), "opencode.platform"),
        ):
            with self.subTest(platform=platform):
                self.setUp()
                self.git("config", "opencode.platform", platform)
                self.prepare("shop.checkout.Checkout")
                self.passed("shop.checkout.Checkout")
                result = self.publish(*installed)
                self.assertEqual(result["status"], "publication-failed", result)
                self.assertIn(expected, result["message"])
                self.assert_nothing_was_published()
                self.assertEqual(self.calls(), [])

    def test_pull_request_counts_classes_left_out(self) -> None:
        names = ["shop.checkout.Checkout", "shop.order.OrderPolicy", "shop.App"]
        types = {name: inventory_item(self.repo, name) for name in names}
        types["shop.order.dao.OrderDao"] = inventory_item(
            self.repo, "shop.order.dao.OrderDao", excluded="純介面"
        )
        save_inventory(self.repo, types)
        plan_tests(
            self.repo,
            {
                "targets": names[:2],
                "skipped": [{"target_class": "App", "reason": "只負責啟動"}],
            },
        )
        self.prepare("shop.checkout.Checkout", plan=False)
        self.passed("shop.checkout.Checkout")
        self.publish("gh")
        for text in ("排在後面的批次 1 個", "AI 判斷不需要測試 1 個", "純介面 1 個"):
            self.assertIn(text, self.bodies()[-1])

    def states(self) -> dict[str, str]:
        inventory = read_inventory(self.repo, self.git("rev-parse", "HEAD"))
        states = classify(self.repo, inventory, read_plan(self.repo))
        return {name: state.status for name, state in states.items()}

    def test_interrupted_run_continues_from_recorded_progress(self) -> None:
        done, stopped, silent = names = (
            "shop.checkout.Checkout",
            "shop.order.OrderPolicy",
            "shop.order.dao.OrderDao",
        )
        self.prepare(*names)
        self.assertEqual(set(self.states().values()), {PENDING})
        self.passed(done)
        self.submit(stopped, outcome="blocked", blocked_reason="規格互相矛盾")
        self.assertEqual(
            self.states(), {done: DONE, stopped: BLOCKED, silent: PENDING}
        )
        # 測試寫好但還沒發布就中斷，下次要先補發；補發後不再出現。
        self.assertEqual(unpublished_runs(self.repo), [self.run_id])
        self.publish("gh")
        self.assertEqual(unpublished_runs(self.repo), [])
        self.assertEqual(self.states()[done], DONE)

        # 沒回報的再派一次；兩次都沒回報就停，不會無限重派。
        self.prepare(silent, plan=False)
        self.assertEqual(self.states()[silent], BLOCKED)


class MarkTest(unittest.TestCase):
    def mark(self, content: str, rules: list[str], assumptions: list[str]) -> tuple[str, list[str]]:
        submission: dict = {"rules": [{"tests": rules}], "assumptions": [{"tests": assumptions}]}
        marked, missing = mark_tests(content.encode(), submission, set(), ascii_only=False)
        return marked.decode(), missing

    def test_only_the_inferred_test_methods_are_marked(self) -> None:
        source = """class T {
    @Test
    void fromSpec() {}

    /** UT-002 說明 */
    @ParameterizedTest
    @MethodSource
    void inferred(int value) {}

    static Stream<Integer> inferred() { return Stream.of(1); }

    private void inferred(String helper) {}

    @Nested
    class Inner {
        @Test void both() {}
    }
}
"""
        marked, missing = self.mark(source, ["fromSpec", "both"], ["inferred", "both", "gone"])
        self.assertEqual(missing, ["gone"])
        self.assertEqual(
            marked,
            source.replace(
                "    @ParameterizedTest", f"    {CHINESE.inferred}\n    @ParameterizedTest"
            ).replace("        @Test void both", f"        {CHINESE.mixed}\n        @Test void both"),
        )
        # 重跑結果相同；規格補上後標記會消失。
        self.assertEqual(self.mark(marked, ["fromSpec", "both"], ["inferred", "both"])[0], marked)
        self.assertEqual(self.mark(marked, ["fromSpec", "inferred", "both"], [])[0], source)

    def test_marks_never_swallow_code_or_change_line_endings(self) -> None:
        marked, _ = self.mark("class T { @Test void a() {} }\n", [], ["a"])
        self.assertEqual(marked, f"class T {{ \n{CHINESE.inferred}\n@Test void a() {{}} }}\n")
        source = "class T {\r\n\t@Test\r\n\tpublic void a() {}\r\n}\r\n"
        marked, _ = self.mark(source, [], ["a"])
        self.assertEqual(marked, source.replace("\t@Test", f"\t{CHINESE.inferred}\r\n\t@Test"))
        self.assertEqual(self.mark(marked, ["a"], [])[0], source)

    def test_marks_fit_every_project_encoding(self) -> None:
        self.assertTrue("".join(ENGLISH).isascii())


class DeclarationLineTest(unittest.TestCase):
    def test_declaration_is_preferred_over_calls_and_comments(self) -> None:
        lines = """
        /** total(x) 的說明 */
        public final class Order {
            private int rate = 3;
            int first() {
                check(1);
                return total(1);
            }
            public Map<String, List<Integer>> total(
                    int amount) {
            }
            void check(int value) {
            }
        }
        """.splitlines()
        for name, expected in {"Order": 3, "total": 9, "check": 12, "rate": 4, "gone": None}.items():
            with self.subTest(name=name):
                self.assertEqual(declaration_line(lines, name), expected)


class GroupingTest(unittest.TestCase):
    def test_feature_packages_win_over_layers(self) -> None:
        classes = [
            "com.shop.order.service.OrderService",
            "com.shop.order.OrderPolicy",
            "com.shop.service.checkout.CheckoutService",
            "com.shop.customer.service.CustomerTagService",
        ]
        self.assertEqual(
            {name: len(items) for name, items in group_by_feature(classes, classes).items()},
            {"checkout": 1, "customer": 1, "order": 2},
        )

    def test_layered_project_is_grouped_by_class_name(self) -> None:
        classes = [
            "com.shop.controller.OrderController",
            "com.shop.service.OrderService",
            "com.shop.service.impl.DefaultOrderItemService",
            "com.shop.dao.JpaOrderDao",
            "com.shop.service.IUserService",
            "com.shop.dao.UserDao",
            "com.shop.util.DateUtils",
            "com.shop.service.MailSender",
        ]
        groups = group_by_feature(classes, classes)
        self.assertEqual(
            {name: len(items) for name, items in groups.items()},
            {"order": 4, "other": 2, "user": 2},
        )

    def test_features_come_from_the_whole_project_not_only_the_targets(self) -> None:
        project = ["com.shop.order.service.OrderService", "com.shop.checkout.Checkout"]
        self.assertEqual(list(group_by_feature(project[:1], project)), ["order"])


class PullRequestBodyTest(unittest.TestCase):
    def report(self, name: str, **submission: object) -> ClassReport:
        return ClassReport(
            f"shop.{name}",
            {
                "outcome": "passed", "decisions": [], "rules": [], "assumptions": [], "untested": [],
                **submission,
            },
            [{"status": "validation-passed", "expected": {}, "rule_issues": [], "mutation": {"total": 9, "detected": 9, "survived": 0}}],
        )

    def test_sections_are_ordered_by_what_the_engineer_needs(self) -> None:
        body = pull_request_body([self.report("Foo")], [], {}, 4, None)
        headings = [line for line in body.splitlines() if line.startswith("## ")]
        self.assertEqual(
            headings,
            [
                "## 1. 要你決定的事",
                "## 2. 測了哪些規則",
                "## 3. 規格沒寫，照現有程式推測",
                "## 4. 突變測試",
                "## 5. 沒有測到的部分",
            ],
        )
        self.assertIn("## 1. 要你決定的事\n\n無\n", body)

    def test_unused_specs_that_name_a_tested_class_need_a_look(self) -> None:
        unused = [
            {"path": "docs/foo.md", "reason": "只寫版面", "mentions": ["Foo", "Other"]},
            {"path": "docs/other.md", "reason": "別的功能", "mentions": ["Other"]},
            {"path": "docs/deploy.md", "reason": "部署步驟", "mentions": []},
        ]
        body = pull_request_body(
            [self.report("Foo")], [], {}, 4, None, unused, ["docs/規則.pdf"]
        )
        decisions = body.split("## 2.")[0]
        self.assertIn("`docs/foo.md`（內文提到 Foo）：只寫版面", decisions)
        self.assertNotIn("docs/other.md", body)
        self.assertNotIn("docs/deploy.md", body)
        self.assertIn("沒有看過的文件：`docs/規則.pdf`", body.split("## 5.")[1])

    def test_surviving_mutations_of_excluded_classes_are_listed(self) -> None:
        failed = ClassReport(
            "shop.Bar",
            None,
            [
                {
                    "status": "mutation-survived",
                    "expected": {},
                    "rule_issues": [],
                    "mutation": {"total": 9, "detected": 4, "survived": 5},
                    "mutation_survivors": [
                        {"line": n, "original": "a < b", "mutated": "a <= b"} for n in range(1, 6)
                    ],
                }
            ],
            "沒通過",
        )
        body = pull_request_body([self.report("Foo")], [failed], {}, 4, None)
        self.assertIn("Bar（沒有收進這個 PR）第 1 行沒抓到：a &lt; b → a &lt;= b", body)
        self.assertIn("Bar 另有 2 個沒抓到的改法未列出", body)

    def test_long_body_keeps_decisions_and_drops_rule_details(self) -> None:
        decision = {"summary": "以哪個為準？", "locations": ["docs/a.md:1"]}
        rules = [
            {"rule": "規則" * 50, "spec": "docs/a.md:1", "tests": ["works"]} for _ in range(30)
        ]
        reports = [self.report(f"Foo{n}", rules=rules, decisions=[decision]) for n in range(10)]
        body = pull_request_body(reports, [], {}, 4, AZURE_DESCRIPTION_LIMIT)
        self.assertLessEqual(description_length(body), AZURE_DESCRIPTION_LIMIT)
        self.assertIn("以哪個為準？", body)
        self.assertIn("- Foo9：30 條", body)
        self.assertIn("## 5. 沒有測到的部分", body)

    def test_unverified_rules_and_changed_expectations_need_a_decision(self) -> None:
        report = self.report("Foo")
        report.validations = [
            {"status": "test-failed", "rule_issues": [], "expected": {"UT-001": "1.01", "UT-002": "拒絕"}},
            {
                **report.validations[0],
                "expected": {"UT-001": "1.00", "UT-002": " 拒絕 "},
                "rule_issues": [
                    {"rule_id": "R-02", "kind": "cannot-test", "reason": "需要真的資料庫", "rule": "重試三次"}
                ],
                "combinations": {
                    "checked": [],
                    "unchecked": [{"rule_id": "R-03", "name": "A × B", "reason": "沒有這種參數"}],
                },
            },
        ]
        body = pull_request_body([report], [], {}, 4, None)
        decisions = body.split("## 2.")[0]
        self.assertIn("規則「重試三次」：AI 說測不到，理由是「需要真的資料庫」", decisions)
        self.assertIn("UT-001：測試失敗後，AI 把預期結果從「1.01」改成「1.00」", decisions)
        self.assertNotIn("UT-002", decisions)
        self.assertIn("A × B 的組合沒有由工具核對（沒有這種參數）", body.split("## 5.")[1])

    def test_impossible_states_do_not_need_a_decision(self) -> None:
        report = self.report("Foo")
        issue = {"kind": "cannot-test", "reason": "公開流程做不到", "rule": "status = UNKNOWN"}
        report.validations[0]["rule_issues"] = [
            {**issue, "rule_id": "S-07"},
            {**issue, "rule_id": "C-02", "kind": "incorrect", "rule": "A × B"},
        ]
        body = pull_request_body([report], [], {}, 4, None)
        decisions = body.split("## 2.")[0]
        self.assertNotIn("UNKNOWN", decisions)
        self.assertIn("A × B", decisions)
        self.assertIn("status = UNKNOWN（AI 說測不到：公開流程做不到）", body.split("## 5.")[1])

    def test_text_from_the_model_cannot_change_the_page(self) -> None:
        self.assertEqual(
            plain("a | b\n<img> ![x](y) @team #12 `List<T>`"),
            "a \\| b &lt;img> !\\[x](y) @\u200bteam #\u200b12 `List<T>`",
        )
        self.assertEqual(plain("只有一個 ` 反引號"), "只有一個  反引號")


if __name__ == "__main__":
    unittest.main()
