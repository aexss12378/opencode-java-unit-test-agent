"""Javadoc 測試共用：取得真的 Checkstyle，每個測試程序只向 Maven 查一次。"""

from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".opencode/tools"))

from java_environment import JavaEnvironment, installed_jdks
from javadoc_style import prepare_style_tool
from validate_javadocs import run_command

if TYPE_CHECKING:
    from javadoc_records import StyleTool


@lru_cache
def style_tool(project_java: int = 11) -> StyleTool:
    """`project_java` 只決定 Checkstyle 版本，實際用本機的 JDK 執行。"""
    # 測試會替換 installed_jdks，所以由呼叫端保證在替換之前先呼叫一次。
    _, home = next(item for item in installed_jdks() if item[0] >= project_java)
    return prepare_style_tool(ROOT, JavaEnvironment(home, project_java, None, {}), run_command)
