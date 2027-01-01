"""用不同長相的 Maven 專案實跑準備與驗證流程；不支援的要在派工前就停止並說明原因。"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path, PurePosixPath
from typing import Any
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from check_unit_test_pull_request import check_pull_request
from prepare_unit_test_workspaces import RequestError, prepare, repo_root
from publish_unit_test import combine
from rank_unit_test_targets import scan
from unit_test_fixtures import add_upstream
from unit_test_pr_body import ClassReport
from validate_unit_test import load_target, validate

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgSign=false"]
JUNIT_5 = "<groupId>org.junit.jupiter</groupId><artifactId>junit-jupiter</artifactId><version>5.12.2</version>"
TESTNG = "<groupId>org.testng</groupId><artifactId>testng</artifactId><version>7.5.1</version>"
FEE = """package example;

public class Fee {
    public int total(int base) {
        return base + 5;
    }
}
"""
FEE_TEST = """package example;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Test;

class FeeTest {
    @Test // UT-001
    void addsFee() {
        assertEquals(EXPECTED, new Fee().total(10));
    }
}
"""
BROKEN = "class BrokenTest { Missing missing; }\n"


def write(path: Path, content: str, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding=encoding)


def pom(
    artifact: str,
    *,
    parent: str = "",
    test_library: str | None = JUNIT_5,
    extra: str = "",
    dependencies: str = "",
    surefire: str = "",
    properties: str = "",
) -> str:
    """有 parent 時，版本、外掛與屬性都由 parent 繼承。"""
    identity = (
        f"<parent><groupId>example</groupId><artifactId>{parent}</artifactId><version>1</version></parent>"
        if parent
        else "<groupId>example</groupId><version>1</version>"
    )
    if test_library:
        dependencies += f"<dependency>{test_library}<scope>test</scope></dependency>"
    shared = (
        ""
        if parent
        else "<properties><maven.compiler.release>17</maven.compiler.release>"
        "<project.build.sourceEncoding>UTF-8</project.build.sourceEncoding>"
        f"{properties}</properties><build><plugins>"
        "<plugin><artifactId>maven-compiler-plugin</artifactId><version>3.13.0</version></plugin>"
        "<plugin><artifactId>maven-surefire-plugin</artifactId><version>3.5.3</version>"
        f"<configuration>{surefire}</configuration></plugin></plugins></build>"
    )
    return (
        '<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion>'
        f"{identity}<artifactId>{artifact}</artifactId>{shared}{extra}"
        f"<dependencies>{dependencies}</dependencies></project>"
    )


@unittest.skipUnless(
    os.environ.get("JAVA_VERSIONS_TEST"),
    "需要網路與 JDK 17；設定 JAVA_VERSIONS_TEST=1 執行",
)
class ProjectShapesTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        for module in ("java_environment", "validate_unit_test"):
            patcher = patch(f"{module}.ENVIRONMENT_RETRY_DELAYS", (5, 20, 60, 120, 240))
            patcher.start()
            self.addCleanup(patcher.stop)

    def git(self, *arguments: str) -> str:
        return subprocess.run(
            [*GIT, *arguments], cwd=self.root, check=True, capture_output=True, text=True
        ).stdout

    def commit(self) -> None:
        self.git("init", "--quiet")
        self.git("add", "--all")
        self.git("commit", "--quiet", "-m", "base")
        add_upstream(self.root)

    def validate(
        self, test_file: str, source: str, target_class: str = "example.Fee"
    ) -> dict[str, Any]:
        """走過盤點、準備與驗證，回傳驗證結果，並確認沒有留下測試檔以外的變更。"""
        self.assertIn(target_class, [item.name for item in scan(self.root) if not item.excluded])
        prepared = prepare(repo_root(str(self.root)), [target_class])
        data = {
            **prepared["worktrees"][0],
            "test_cases": [{"id": "UT-001", "scenario": "s", "expected": "e", "evidence": "x"}],
        }
        target = load_target(self.root, data)
        self.assertEqual(target.test_file, test_file)
        write(target.worktree / target.test_file, source)
        result = validate(target, data)
        tracked = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=target.worktree, check=True, capture_output=True, text=True,
        ).stdout
        self.assertEqual(tracked, "")
        # 第二次驗證時已經有建置產物。
        self.assertEqual(validate(target, data)["status"], result["status"])
        return dict(result)

    def assert_passed(self, result: dict[str, Any]) -> None:
        self.assertEqual(result["status"], "validation-passed", result)
        self.assertGreater(result["validation"]["mutation"]["total"], 0)

    def create_modules(self) -> None:
        write(
            self.root / "pom.xml",
            pom("parent", test_library=None, extra="<packaging>pom</packaging><modules>"
                "<module>common</module><module>services/app</module></modules>")
            # 舊版 maven-compiler-plugin 找不到指定的測試檔時會編譯全部測試。
            .replace("<version>3.13.0</version>", "<version>3.8.1</version>"),
        )
        write(self.root / "common/pom.xml", pom("common", parent="parent"))
        write(
            self.root / "common/src/main/java/example/common/Rate.java",
            "package example.common;\n\npublic class Rate {\n    public static int fee() { return 5; }\n}\n",
        )
        # 其他模組與同模組裡編譯不過的測試，都不能影響候選測試。
        write(self.root / "common/src/test/java/BrokenTest.java", BROKEN)
        write(self.root / "services/app/src/test/java/BrokenTest.java", BROKEN)
        write(
            self.root / "services/app/pom.xml",
            pom(
                "app",
                parent="parent",
                dependencies="<dependency><groupId>example</groupId><artifactId>common</artifactId>"
                "<version>1</version></dependency>",
            ).replace("</version></parent>", "</version><relativePath>../../pom.xml</relativePath></parent>"),
        )
        write(
            self.root / "services/app/src/main/java/example/Fee.java",
            FEE.replace("base + 5", "base + example.common.Rate.fee()"),
        )
        self.commit()

    def test_multiple_modules(self) -> None:
        self.create_modules()
        self.assert_passed(
            self.validate(
                "services/app/src/test/java/example/FeeTest.java", FEE_TEST.replace("EXPECTED", "15")
            )
        )

    def test_group_is_verified_in_every_module(self) -> None:
        self.create_modules()
        base = self.git("rev-parse", "HEAD").strip()
        rate_test = FEE_TEST.replace("package example;", "package example.common;").replace(
            "class FeeTest", "class RateTest"
        ).replace("new Fee().total(10)", "Rate.fee()")
        sources = {
            "example.Fee": ("services/app", FEE_TEST.replace("EXPECTED", "15")),
            # 只有這個模組的測試會失敗。
            "example.common.Rate": ("common", rate_test.replace("EXPECTED", "6")),
        }

        def pick(worktree: Path, report: ClassReport, found: PurePosixPath, _java: object) -> None:
            module, source = sources[report.target_class]
            self.assertEqual(found.as_posix(), module)
            path = f"src/test/java/{report.target_class.replace('.', '/')}Test.java"
            write(worktree / module / path, source)
            self.git("add", "--all", "*Test.java")
            self.git("commit", "--quiet", "-m", "test")

        reports = [ClassReport(name) for name in sources]
        with patch("publish_unit_test.pick_commit", pick):
            self.assertEqual(combine(self.root, base, reports), 1)
        self.assertIsNone(reports[0].excluded_reason)
        self.assertIn("expected: <6> but was: <5>", reports[1].excluded_reason or "")

    def test_pull_request_check_in_a_module(self) -> None:
        self.create_modules()
        self.git("branch", "base")
        for expected in ("15", "16"):
            write(
                self.root / "services/app/src/test/java/example/FeeTest.java",
                FEE_TEST.replace("EXPECTED", expected),
            )
            self.git("add", "services/app/src/test")
            self.git("commit", "--quiet", "-m", "test")
            self.assertEqual(check_pull_request(self.root, "base"), expected == "15")

    def test_project_in_a_subdirectory_without_wrapper(self) -> None:
        write(self.root / "frontend/package.json", "{}")
        write(self.root / "backend/pom.xml", pom("backend"))
        write(self.root / "backend/src/main/java/example/Fee.java", FEE)
        self.commit()
        self.assert_passed(
            self.validate(
                "backend/src/test/java/example/FeeTest.java", FEE_TEST.replace("EXPECTED", "15")
            )
        )

    def create_restrictive(self) -> None:
        """專案設定略過測試、忽略失敗，並寫死 argLine。"""
        write(
            self.root / "pom.xml",
            pom(
                "restrictive",
                properties="<skipTests>true</skipTests><maven.test.skip>true</maven.test.skip>",
                surefire="<argLine>-Xmx256m -Dfee.mode=x</argLine><skip>true</skip>"
                "<testFailureIgnore>true</testFailureIgnore><forkCount>0</forkCount>",
            ),
        )
        write(self.root / "src/main/java/example/Fee.java", FEE)
        self.commit()

    def test_settings_that_skip_tests_or_drop_coverage(self) -> None:
        self.create_restrictive()
        self.assert_passed(
            self.validate("src/test/java/example/FeeTest.java", FEE_TEST.replace("EXPECTED", "15"))
        )

    def test_ignored_failures_are_still_reported(self) -> None:
        self.create_restrictive()
        result = self.validate(
            "src/test/java/example/FeeTest.java", FEE_TEST.replace("EXPECTED", "16")
        )
        self.assertEqual(result["status"], "test-failed", result)

    def test_big5_source(self) -> None:
        write(
            self.root / "pom.xml",
            pom("big5").replace("UTF-8", "Big5"),
        )
        # 「許功蓋」的 Big5 第二個位元組是反斜線，直接當 UTF-8 解析會弄壞字串。
        write(
            self.root / "src/main/java/example/Fee.java",
            FEE.replace("}\n}", '}\n\n    public String name(int kind) {\n'
                        '        return kind > 1 ? "許功蓋" : "一般"; // 許功蓋\n    }\n}'),
            encoding="big5",
        )
        self.commit()
        extra = (
            "\n    @Test\n    void names() {\n"
            '        assertEquals("\\u8a31\\u529f\\u84cb", new Fee().name(2));\n'
            '        assertEquals("\\u4e00\\u822c", new Fee().name(1));\n    }\n}\n'
        )
        source = FEE_TEST.replace("EXPECTED", "15").rstrip().removesuffix("}") + extra
        self.assert_passed(self.validate("src/test/java/example/FeeTest.java", source))

    def test_unsupported_projects_stop_before_any_work_is_assigned(self) -> None:
        for library, message in ((TESTNG, "TestNG"), (None, "JUnit")):
            with self.subTest(library=library):
                write(self.root / "pom.xml", pom("unsupported", test_library=library))
                write(self.root / "src/main/java/example/Fee.java", FEE)
                self.commit()
                with self.assertRaisesRegex(RequestError, message):
                    prepare(repo_root(str(self.root)), ["example.Fee"])
                self.assertEqual(self.git("worktree", "list").count("\n"), 1)

    def test_project_that_does_not_compile_stops_with_the_reason(self) -> None:
        write(self.root / "pom.xml", pom("broken"))
        write(self.root / "src/main/java/example/Fee.java", FEE)
        write(self.root / "src/main/java/example/Other.java", "class Other { Missing missing; }\n")
        self.commit()
        with self.assertRaisesRegex(RequestError, r"Other\.java"):
            prepare(repo_root(str(self.root)), ["example.Fee"])


if __name__ == "__main__":
    unittest.main()
