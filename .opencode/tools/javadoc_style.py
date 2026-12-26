"""以 Checkstyle 內建的檢查判斷 Javadoc 有沒有漏寫、格式是否符合業界規範。

規則與出處寫在 `javadoc/checkstyle.xml`。Checkstyle 由受測專案的 Maven 下載，不會改動專案的 pom.xml。
"""

from __future__ import annotations

import os
import re
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from java_environment import (
    JavaEnvironment,
    RunCommand,
    ToolDownloadError,
    tool_classpath,
)
from javadoc_records import StyleTool, StyleViolation

STYLE_DIRECTORY = Path(__file__).resolve().parent / "javadoc"
TIMEOUT_SECONDS = 600
# 10.x 需要 Java 11；9.3 是最後一個能在 Java 8 執行的版本。
VERSION = "10.26.1"
JAVA_8_VERSION = "9.3"
# 9.3 沒有行內 {@return} 的設定（Java 16 才有這種寫法），欄位的可見範圍則用 scope 設定。
JAVA_8_CONFIG = (
    (r'\n *<property name="allowInlineReturn" value="true"/>', ""),
    (
        r'(<module name="JavadocVariable">\s*<property )name="accessModifiers" value="public, protected"',
        r'\1name="scope" value="protected"',
    ),
)


class StyleError(RuntimeError):
    """Checkstyle 無法執行；不是 Javadoc 的錯誤。"""


def prepare_style_tool(
    project: Path, java: JavaEnvironment, run: RunCommand
) -> StyleTool:
    version = VERSION if java.version >= 11 else JAVA_8_VERSION
    with tempfile.TemporaryDirectory(prefix="opencode-javadoc-") as temporary:
        try:
            classpath = tool_classpath(
                project,
                STYLE_DIRECTORY / "pom.xml",
                Path(temporary).resolve(),
                java.home,
                run,
                dict(os.environ),
                f"-Dcheckstyle.version={version}",
            )
        except ToolDownloadError as error:
            raise StyleError(f"無法取得 Checkstyle：{error}") from error
    return {"version": version, "classpath": classpath, "java_home": str(java.home)}


def style_config(version: str) -> str:
    config = (STYLE_DIRECTORY / "checkstyle.xml").read_text(encoding="utf-8")
    if version == JAVA_8_VERSION:
        for pattern, replacement in JAVA_8_CONFIG:
            config, count = re.subn(pattern, replacement, config)
            if count != 1:
                raise StyleError(f"checkstyle.xml 找不到要替換的設定：{pattern}")
    return config


def check_style(
    root: Path, paths: list[str], tool: StyleTool, run: RunCommand
) -> dict[str, list[StyleViolation]]:
    """回傳各檔案違反的規則；沒有違反的檔案不列出。"""
    # Checkstyle 的語法不支援模組宣告；規範也沒有要求。
    files = {
        str((root / path).resolve()): path
        for path in paths
        if Path(path).name != "module-info.java"
    }
    if not files:
        return {}
    with tempfile.TemporaryDirectory(prefix="opencode-javadoc-") as temporary:
        work = Path(temporary).resolve()
        config, report = work / "checkstyle.xml", work / "report.xml"
        config.write_text(style_config(tool["version"]), encoding="utf-8")
        # 一次傳入全部檔案時，大專案的命令會超過作業系統的長度上限。
        names = list(files)
        found: dict[str, list[StyleViolation]] = {}
        for start in range(0, len(names), 100):
            report.unlink(missing_ok=True)
            result = run(
                [
                    str(Path(tool["java_home"]) / "bin/java"),
                    "-cp",
                    tool["classpath"],
                    "com.puppycrawl.tools.checkstyle.Main",
                    "-c",
                    str(config),
                    "-f",
                    "xml",
                    "-o",
                    str(report),
                    *names[start : start + 100],
                ],
                cwd=work,
                timeout=TIMEOUT_SECONDS,
                env=dict(os.environ),
            )
            try:
                document = ET.parse(report).getroot()
            except (OSError, ET.ParseError) as error:
                output = (result.stdout + result.stderr).strip()[-2_000:]
                raise StyleError(f"Checkstyle 執行失敗：{output}") from error
            checked = {item.get("name", "") for item in document.iter("file")}
            if checked != set(names[start : start + 100]):
                raise StyleError("Checkstyle 沒有檢查全部檔案")
            for item in document.iter("file"):
                violations: list[StyleViolation] = []
                for entry in item.iter("error"):
                    violation: StyleViolation = {
                        "line": int(entry.get("line", "0")),
                        # 解析失敗時訊息帶有整份堆疊，只留第一行。
                        "message": (entry.get("message", "").splitlines() or [""])[0],
                        "check": entry.get("source", "").rsplit(".", 1)[-1],
                    }
                    if violation not in violations:
                        violations.append(violation)
                if violations:
                    found[files[item.get("name", "")]] = violations
    return found
