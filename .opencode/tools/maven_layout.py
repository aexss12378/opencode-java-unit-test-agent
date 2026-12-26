"""找出受測類別屬於哪個 Maven 模組，以及要從哪個目錄建置。

模組以相對於專案根目錄的路徑表示；`.` 就是根目錄本身。
"""

from __future__ import annotations

import codecs
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath

from unit_test_worktree import WORKTREE_DIRECTORY, WorktreeError

ROOT = PurePosixPath(".")
SOURCE_ROOT = PurePosixPath("src/main/java")
TEST_ROOT = PurePosixPath("src/test/java")
# 這些目錄不會有專案自己的模組；`src` 裡的 pom.xml 通常是測試用的範例。
IGNORED_DIRECTORIES = {WORKTREE_DIRECTORY, "build", "node_modules", "src", "target"}
SOURCE_LOCATION = re.compile(rf"(?:.+/)?{SOURCE_ROOT}/.+")
SPECIFICATION_LOCATION = re.compile(r"(?:.+/)?(?:README[^/]*|(?:docs|openspec/specs|src/main/resources)/.+)")
DECLARED_ENCODING = re.compile(
    r"<project\.build\.sourceEncoding>\s*([\w.-]+)\s*</project\.build\.sourceEncoding>"
)


class LayoutError(WorktreeError):
    """專案結構不支援；訊息可安全回傳給代理。"""


def project_directories(repo: Path) -> list[Path]:
    """由上往下列出可能是模組的目錄。"""
    found = []
    for current, names, _ in os.walk(repo):
        names[:] = sorted(
            name for name in names if name not in IGNORED_DIRECTORIES and not name.startswith(".")
        )
        found.append(Path(current))
    return found


def source_modules(repo: Path) -> list[PurePosixPath]:
    return [
        PurePosixPath(directory.relative_to(repo).as_posix())
        for directory in project_directories(repo)
        if (directory / SOURCE_ROOT).is_dir()
    ]


def documentation_files(repo: Path) -> list[Path]:
    """專案根目錄與各模組的 README*、docs/ 和 openspec/specs/。"""
    folders = [repo, *(d for d in project_directories(repo) if (d / "pom.xml").is_file())]
    return sorted(
        {
            path
            for folder in folders
            for pattern in ("README*", "docs/**/*", "openspec/specs/**/*")
            for path in folder.glob(pattern)
            if path.is_file()
        }
    )


def class_path(target_class: str) -> PurePosixPath:
    return PurePosixPath(*target_class.split(".")).with_suffix(".java")


def find_module(repo: Path, target_class: str) -> PurePosixPath:
    modules = [
        module
        for module in source_modules(repo)
        if (repo / module / SOURCE_ROOT / class_path(target_class)).is_file()
    ]
    if not modules:
        raise LayoutError(f"正式原始碼中找不到 {target_class}")
    if len(modules) > 1:
        names = "、".join(map(str, modules))
        raise LayoutError(f"{target_class} 同時存在於多個模組，無法判斷要測哪一個：{names}")
    return modules[0]


def source_path(repo: Path, target_class: str) -> PurePosixPath:
    return find_module(repo, target_class) / SOURCE_ROOT / class_path(target_class)


def candidate_file(module: PurePosixPath, target_class: str) -> PurePosixPath:
    return module / TEST_ROOT / class_path(f"{target_class}Test")


def unsupported_modules(repo: Path) -> list[str]:
    """有 pom.xml，但正式原始碼不在 Maven 標準位置的模組；列出來，避免默默漏掉。"""
    found = []
    for directory in project_directories(repo):
        pom = directory / "pom.xml"
        if (
            pom.is_file()
            and not (directory / SOURCE_ROOT).is_dir()
            and re.search(r"<sourceDirectory>", pom.read_text("utf-8", "replace"))
        ):
            found.append(directory.relative_to(repo).as_posix())
    return found


def declared_modules(directory: Path) -> set[Path]:
    """回傳 `<modules>` 直接列出的目錄；只在特定 profile 啟用的不算。"""
    try:
        root = ET.parse(directory / "pom.xml").getroot()
    except (ET.ParseError, OSError) as exc:
        raise LayoutError(f"無法解析 {directory.name}/pom.xml") from exc
    found = set()
    for container in root:
        if container.tag.rsplit("}", 1)[-1] != "modules":
            continue
        for item in container:
            path = (directory / (item.text or "").strip()).resolve()
            found.add(path.parent if path.is_file() else path)
    return found


def reactor(directory: Path) -> list[Path]:
    """從這個目錄建置時會包含的全部目錄。"""
    found: list[Path] = []
    pending = [directory.resolve()]
    while pending:
        current = pending.pop()
        if current not in found and (current / "pom.xml").is_file():
            found.append(current)
            pending += sorted(declared_modules(current), reverse=True)
    return found


def build_root(repo: Path, module: PurePosixPath) -> Path:
    """最上層、而且建置範圍包含此模組的目錄；相依的其他模組才能一起編譯。"""
    directory = (repo / module).resolve()
    if not (directory / "pom.xml").is_file():
        raise LayoutError(missing_pom_message(directory, module))
    parents = [repo.joinpath(*module.parts[:end]) for end in range(len(module.parts))]
    for candidate in parents:
        if (candidate / "pom.xml").is_file() and directory in reactor(candidate):
            return candidate.resolve()
    return directory


def missing_pom_message(directory: Path, module: PurePosixPath) -> str:
    place = "專案根目錄" if module == ROOT else str(module)
    for tool, names in (
        ("Gradle", ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts")),
        ("Ant", ("build.xml",)),
    ):
        if any((directory / name).is_file() for name in names):
            return f"{place} 使用 {tool} 建置；目前只支援 Maven"
    return f"{place} 沒有 pom.xml；目前只支援 Maven"


def is_source(location: str) -> bool:
    return SOURCE_LOCATION.fullmatch(location) is not None


def is_specification(location: str) -> bool:
    """規格可以放在專案根目錄或各模組的 README*、docs/、openspec/specs/ 與 src/main/resources/。"""
    path = re.split(r"[:#]", location, maxsplit=1)[0]
    return not path.endswith(".java") and SPECIFICATION_LOCATION.fullmatch(path) is not None


def python_codec(name: str) -> str | None:
    """Java 的編碼名稱換成 Python 的；微軟的 950 包含 Big5 的全部字元。"""
    name = name.lower()
    if name in ("big5", "ms950", "x-windows-950"):
        return "cp950"
    try:
        return codecs.lookup(name).name
    except LookupError:
        return None


def declared_codec(path: Path) -> str | None:
    """往上找最近一個宣告原始碼編碼的 pom.xml，到 Git 根目錄為止。"""
    for directory in path.resolve().parents:
        pom = directory / "pom.xml"
        match = DECLARED_ENCODING.search(pom.read_text("utf-8", "replace")) if pom.is_file() else None
        if match:
            return python_codec(match[1])
        if (directory / ".git").exists():
            break
    return None


def source_codec(content: bytes, path: Path) -> str:
    """判斷原始碼的編碼；不是 UTF-8 時，依 pom.xml 宣告的編碼，沒有宣告時試台灣常見的 Big5。"""
    declared = declared_codec(path)
    if content.isascii():
        # 看不出編碼；之後寫入中文時要照專案宣告的編碼。
        return declared or "utf-8"
    try:
        content.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        return declared if declared not in (None, "utf-8") else "cp950"


def read_source(path: Path) -> str:
    """讀取原始碼或文件；編碼的判斷見 source_codec。"""
    content = path.read_bytes()
    return content.decode(source_codec(content, path), "replace")
