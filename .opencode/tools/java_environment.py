"""判斷受測專案需要的 Java 版本，並在本機找出對應的 JDK。"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import chain
from pathlib import Path, PurePosixPath
from typing import Protocol

from maven_layout import ROOT
from unit_test_records import JavaSummary

MAVEN_TIMEOUT_SECONDS = 600
PROBE_TIMEOUT_SECONDS = 30
# 下載或網路問題的重試間隔（秒）。
ENVIRONMENT_RETRY_DELAYS = (5, 20)
ENVIRONMENT_PROBLEM = re.compile(
    r"Failed to fetch|Failed to validate Maven distribution|^(?:curl|wget): "
    r"|Could not transfer artifact|Connection (?:refused|reset|timed out)|(?:Read|connect) timed out"
    r"|UnknownHostException|Unknown host|Temporary failure in name resolution"
    r"|status(?: code)?: ?(?:429|5\d\d)|No space left on device"
    # Maven 3.5 會把限流的錯誤訊息當成下載成功，存進本機儲存庫。
    r"|Non-parseable POM \S*[/\\]\.m2[/\\]",
    re.MULTILINE | re.IGNORECASE,
)
# 3.2.0 仍可在舊版 Maven Wrapper 與 Java 8 執行；較新的版本需要 Maven 3.6.3 以上。
EFFECTIVE_POM_GOAL = "org.apache.maven.plugins:maven-help-plugin:3.2.0:effective-pom"
# 3.1.2 仍可在舊版 Maven Wrapper 與 Java 8 執行。
CLASSPATH_GOAL = "org.apache.maven.plugins:maven-dependency-plugin:3.1.2:build-classpath"
OLDEST_JAVA = 8
JAVA_HOME_SETTING = "opencode.javaHome"
# JaCoCo 官方宣布正式支援各 Java 版本的最早版本：https://www.jacoco.org/jacoco/trunk/doc/changes.html
JACOCO_MINIMUM = {
    9: "0.8.0",
    10: "0.8.1",
    11: "0.8.3",
    17: "0.8.8",
    21: "0.8.11",
    25: "0.8.14",
    26: "0.8.15",
}
# 較舊的 Surefire 不支援 JUnit 5，報告也沒有突變測試需要的測試 classpath。
SUREFIRE_MINIMUM = "2.22.2"
# 只在專案沒有指定 JaCoCo 版本時使用。
DEFAULT_JACOCO_VERSION = "0.8.15"
JACOCO_PLUGIN = ("org.jacoco", "jacoco-maven-plugin")
SUREFIRE_PLUGIN = ("org.apache.maven.plugins", "maven-surefire-plugin")
JDK_LOCATIONS = (
    "/usr/lib/jvm/*",
    "/usr/java/*",
    "/opt/java/*",
    "/Library/Java/JavaVirtualMachines/*/Contents/Home",
    "/opt/homebrew/opt/openjdk*/libexec/openjdk.jdk/Contents/Home",
    "/usr/local/opt/openjdk*/libexec/openjdk.jdk/Contents/Home",
    "~/Library/Java/JavaVirtualMachines/*/Contents/Home",
    "~/.sdkman/candidates/java/*",
    "~/.jdks/*",
)


class RunCommand(Protocol):
    def __call__(
        self, command: list[str], /, *, cwd: Path, timeout: int, env: dict[str, str] | None
    ) -> subprocess.CompletedProcess[str]:
        """`env` 必須明確指定；None 代表沿用全部環境變數，包含憑證。"""


class JavaEnvironmentError(RuntimeError):
    """可安全回傳給代理的 Java 環境錯誤。"""


class ToolDownloadError(RuntimeError):
    """無法用 Maven 取得檢查工具。"""


class ToolNetworkError(ToolDownloadError):
    """重試後仍然下載失敗的網路問題。"""


@dataclass(frozen=True)
class BuildSettings:
    """專案設定中會影響驗證的部分。"""

    source_encoding: str = "UTF-8"
    # 驗證時要覆寫的 Surefire 設定。
    surefire: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class JavaEnvironment:
    home: Path
    version: int
    # 專案沒有宣告 Java 版本時為 None。
    required: int | None
    # 專案的 JaCoCo 與 Surefire 版本。
    plugin_versions: dict[tuple[str, str], str]
    settings: BuildSettings = field(default_factory=BuildSettings)

    @property
    def plugin_upgrades(self) -> dict[tuple[str, str], str]:
        """專案的外掛太舊、無法用這版 JDK 驗證時，列出最低可用版本。"""
        minimums = {JACOCO_PLUGIN: jacoco_minimum(self.version), SUREFIRE_PLUGIN: SUREFIRE_MINIMUM}
        return {
            plugin: minimum
            for plugin, minimum in minimums.items()
            if minimum is not None
            and plugin in self.plugin_versions
            and _numbers(self.plugin_versions[plugin]) < _numbers(minimum)
        }

    @property
    def jacoco_version(self) -> str:
        return self.plugin_upgrades.get(JACOCO_PLUGIN) or self.plugin_versions.get(
            JACOCO_PLUGIN, DEFAULT_JACOCO_VERSION
        )

    @property
    def jacoco_report_goal(self) -> str:
        """寫明版本：多模組的其他模組沒有宣告 JaCoCo 時，Maven 才不會各自找最新版。"""
        return f"{JACOCO_PLUGIN[0]}:{JACOCO_PLUGIN[1]}:{self.jacoco_version}:report"

    def summary(self) -> JavaSummary:
        result: JavaSummary = {"jdk_version": self.version}
        if self.required not in (None, self.version):
            result["note"] = f"專案宣告 Java {self.required}，實際用 JDK {self.version} 執行。"
        if self.plugin_upgrades:
            result["plugin_upgrades"] = [
                {
                    "plugin": plugin[1],
                    "project_version": self.plugin_versions[plugin],
                    "validation_version": minimum,
                }
                for plugin, minimum in self.plugin_upgrades.items()
            ]
        return result


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", version)[:3])


def jacoco_minimum(java_version: int) -> str | None:
    if java_version <= OLDEST_JAVA:
        return None
    known = [version for version in JACOCO_MINIMUM if version >= java_version]
    return JACOCO_MINIMUM[min(known, default=max(JACOCO_MINIMUM))]


def parse_java_version(value: str | None) -> int | None:
    match = re.fullmatch(r"(?:1\.)?(\d+)", (value or "").strip())
    return int(match.group(1)) if match else None


def jdk_version(home: Path) -> int | None:
    """以 javac 確認這是可編譯的 JDK，而不是只有執行環境的 JRE。"""
    javac = home / "bin/javac"
    if not javac.is_file():
        return None
    try:
        result = subprocess.run(
            [str(javac), "-version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    # Java 8 把版本寫到 stderr，之後的版本寫到 stdout。
    match = re.search(r"^javac (?:1\.)?(\d+)", result.stdout + "\n" + result.stderr, re.MULTILINE)
    return int(match.group(1)) if match else None


def installed_jdks() -> Iterator[tuple[int, Path]]:
    """依序列出本機的 JDK；目前使用中的 JDK 排在最前面。"""
    candidates: list[Path] = []
    if os.environ.get("JAVA_HOME"):
        candidates.append(Path(os.environ["JAVA_HOME"]))
    javac = shutil.which("javac")
    if javac:
        candidates.append(Path(javac).resolve().parents[1])
    # GitHub Actions 等環境以 JAVA_HOME_17_X64 之類的變數列出各版 JDK。
    candidates += [
        Path(value)
        for name, value in sorted(os.environ.items())
        if re.fullmatch(r"JAVA_HOME_\d+.*", name) and value
    ]
    for pattern in JDK_LOCATIONS:
        location = Path(pattern).expanduser()
        candidates += sorted(Path(location.anchor).glob(str(location.relative_to(location.anchor))))

    seen: set[Path] = set()
    for candidate in candidates:
        resolved = candidate.resolve()
        # macOS 的 /usr/bin/javac 是轉接程式，解析後不是 JDK 目錄，會在版本檢查時排除。
        if resolved in seen:
            continue
        seen.add(resolved)
        version = jdk_version(resolved)
        if version is not None:
            yield version, resolved


def _child(node: ET.Element | None, name: str) -> ET.Element | None:
    if node is None:
        return None
    return next((child for child in node if child.tag.rsplit("}", 1)[-1] == name), None)


def _children(node: ET.Element | None, name: str) -> list[ET.Element]:
    child = _child(node, name)
    return [] if child is None else list(child)


def _text(node: ET.Element | None, name: str) -> str | None:
    child = _child(node, name)
    return child.text if child is not None else None


def read_effective_pom(path: Path) -> tuple[int | None, dict[tuple[str, str], str]]:
    """回傳專案需要的 Java 版本（沒有宣告時為 None），以及 JaCoCo 與 Surefire 的版本。"""
    root = ET.parse(path).getroot()
    properties = _child(root, "properties")
    build = _child(root, "build")
    plugins: dict[str | None, ET.Element] = {}
    # 後面的 plugins 是實際啟用的外掛，優先於 pluginManagement。
    for container in (_child(_child(build, "pluginManagement"), "plugins"), _child(build, "plugins")):
        for plugin in container if container is not None else ():
            plugins[_text(plugin, "artifactId")] = plugin
    configuration = _child(plugins.get("maven-compiler-plugin"), "configuration")

    def declared(*names: str) -> int | None:
        # release 優先於 target；外掛設定優先於同名屬性。
        for name in names:
            for value in (_text(configuration, name), _text(properties, f"maven.compiler.{name}")):
                version = parse_java_version(value)
                if version is not None:
                    return version
        return None

    versions = [
        version
        for version in (
            declared("release", "target", "source"),
            declared("testRelease", "testTarget"),
        )
        if version is not None
    ]
    required = max(OLDEST_JAVA, *versions) if versions else None
    versions_by_plugin = {
        plugin: version
        for plugin in (JACOCO_PLUGIN, SUREFIRE_PLUGIN)
        if (version := _text(plugins.get(plugin[1]), "version"))
    }
    return required, versions_by_plugin


def read_build_settings(path: Path) -> BuildSettings:
    """讀取原始碼編碼，以及會讓測試沒執行、失敗被忽略或量不到覆蓋率的 Surefire 設定。"""
    root = ET.parse(path).getroot()
    plugins = {
        _text(plugin, "artifactId"): plugin
        for plugin in _children(_child(root, "build"), "plugins")
    }

    def configuration(artifact: str, name: str, execution_id: str | None = None) -> str | None:
        """executions 的設定優先於外掛層級。"""
        plugin = plugins.get(artifact)
        for execution in _children(plugin, "executions"):
            if _text(execution, "id") == execution_id:
                value = _text(_child(execution, "configuration"), name)
                if value is not None:
                    return value
        return _text(_child(plugin, "configuration"), name)

    encoding = configuration("maven-compiler-plugin", "encoding", "default-compile") or _text(
        _child(root, "properties"), "project.build.sourceEncoding"
    )
    surefire = {"skip": "false", "skipTests": "false", "testFailureIgnore": "false"}
    # JaCoCo 和突變測試都需要獨立的 JVM。
    if (configuration("maven-surefire-plugin", "forkCount", "default-test") or "").strip() == "0":
        surefire["forkCount"] = "1"
    if (configuration("maven-surefire-plugin", "forkMode", "default-test") or "").strip() == "never":
        surefire["forkMode"] = "once"
    # JaCoCo 以屬性傳入 agent；專案寫死 argLine 時會被蓋掉，要把屬性加回去。
    argument_line = configuration("maven-surefire-plugin", "argLine", "default-test")
    agent = configuration("jacoco-maven-plugin", "propertyName") or "argLine"
    if argument_line is not None and f"{{{agent}}}" not in argument_line:
        surefire["argLine"] = f"@{{{agent}}} {argument_line.strip()}"
    return BuildSettings((encoding or "").strip() or "UTF-8", surefire)


def environment_problem(output: str) -> str | None:
    """回傳第一行顯示環境問題的訊息；已經開始編譯測試時視為測試本身的問題。"""
    if ".java:[" in output:
        return None
    return next(
        (line.strip() for line in output.splitlines() if ENVIRONMENT_PROBLEM.search(line)),
        None,
    )


def maven_command(project: Path) -> list[str]:
    """由建置目錄往上找 Maven Wrapper，到 Git 根目錄為止；沒有時使用本機的 mvn。"""
    for directory in (project, *project.parents):
        wrapper = directory / "mvnw"
        if os.access(wrapper, os.X_OK):
            return [str(wrapper)]
        # 在 Windows 提交的 mvnw 常沒有執行權限；換行是 CRLF 時 sh 也無法執行。
        if wrapper.is_file() and b"\r\n" not in wrapper.read_bytes():
            return ["sh", str(wrapper)]
        if (directory / ".git").exists():
            break
    if shutil.which("mvn") is None:
        raise JavaEnvironmentError("專案沒有可用的 mvnw，本機也找不到 mvn，請先安裝 Maven")
    return ["mvn"]


def tool_classpath(
    project: Path,
    pom: Path,
    work: Path,
    java_home: Path,
    run: RunCommand,
    environment: dict[str, str],
    *properties: str,
) -> str:
    """用受測專案的 Maven 下載 `pom` 列出的檢查工具，回傳 classpath；不會改動專案。"""
    output = work / "classpath.txt"
    for delay in (*ENVIRONMENT_RETRY_DELAYS, None):
        result = run(
            [
                *maven_command(project),
                "-B",
                "-f",
                str(pom),
                CLASSPATH_GOAL,
                f"-Dmdep.outputFile={output}",
                *properties,
            ],
            cwd=project,
            timeout=MAVEN_TIMEOUT_SECONDS,
            env={**environment, "JAVA_HOME": str(java_home)},
        )
        if result.returncode == 0:
            return output.read_text(encoding="utf-8").strip()
        log = result.stdout + "\n" + result.stderr
        problem = environment_problem(log)
        # 124 是逾時、130 是取消，都不重試。
        if result.returncode in (124, 130) or problem is None:
            raise ToolDownloadError(log.strip()[-2_000:])
        if delay is None:
            raise ToolNetworkError(problem)
        time.sleep(delay)
    raise AssertionError("重試迴圈一定會結束")


def inspect_project(
    project: Path, java_home: Path, run: RunCommand
) -> tuple[int | None, dict[tuple[str, str], str], BuildSettings]:
    """由 Maven 展開 parent、profile 與屬性，避免自行猜測 pom.xml 的繼承結果。"""
    with tempfile.TemporaryDirectory(prefix="opencode-java-") as work:
        output = Path(work) / "effective-pom.xml"
        for delay in (*ENVIRONMENT_RETRY_DELAYS, None):
            result = run(
                [
                    *maven_command(project),
                    "-B",
                    "-N",
                    EFFECTIVE_POM_GOAL,
                    f"-Doutput={output}",
                ],
                cwd=project,
                timeout=MAVEN_TIMEOUT_SECONDS,
                env={**os.environ, "JAVA_HOME": str(java_home), "CI": "true", "TERM": "dumb"},
            )
            problem = environment_problem(result.stdout + "\n" + result.stderr)
            # 124 是逾時、130 是取消，都不重試。
            if result.returncode in (0, 124, 130) or problem is None or delay is None:
                break
            time.sleep(delay)
        if result.returncode != 0:
            detail = (result.stdout + result.stderr).strip()[-2_000:]
            raise JavaEnvironmentError(f"無法由 Maven 取得專案的 Java 版本：{detail}")
        try:
            return (*read_effective_pom(output), read_build_settings(output))
        except (ET.ParseError, OSError) as exc:
            raise JavaEnvironmentError("無法解析 Maven 產生的 effective POM") from exc


def configured_java_home(project: Path, run: RunCommand) -> tuple[int, Path] | None:
    result = run(
        ["git", "config", "--get", JAVA_HOME_SETTING],
        cwd=project,
        timeout=PROBE_TIMEOUT_SECONDS,
        env=None,
    )
    value = result.stdout.strip()
    if result.returncode != 0 or not value:
        return None
    home = Path(value).expanduser()
    version = jdk_version(home)
    if version is None:
        raise JavaEnvironmentError(f"git config {JAVA_HOME_SETTING} 指向的不是 JDK：{value}")
    return version, home


def resolve_java(
    project: Path, run: RunCommand, module: PurePosixPath = ROOT
) -> JavaEnvironment:
    """選出與專案宣告版本相同的 JDK；本機沒有時停止，不改用其他版本。

    多模組時傳入受測類別所在的模組，各模組宣告的版本可能不同。
    """
    configured = configured_java_home(project, run)
    jdks = installed_jdks()
    current = configured or next(jdks, None)
    if current is None:
        raise JavaEnvironmentError("本機找不到任何 JDK，請先安裝 JDK 並設定 JAVA_HOME")
    required, plugin_versions, settings = inspect_project(project / module, current[1], run)
    if configured or required is None:
        return JavaEnvironment(current[1], current[0], required, plugin_versions, settings)

    found: set[int] = set()
    for version, home in chain([current], jdks):
        if version == required:
            return JavaEnvironment(home, version, required, plugin_versions, settings)
        found.add(version)
    available = "、".join(map(str, sorted(found)))
    raise JavaEnvironmentError(
        f"專案需要 JDK {required}，但本機只找到 JDK {available}。請安裝 JDK {required} 後再執行。"
    )
