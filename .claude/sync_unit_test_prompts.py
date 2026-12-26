"""由 .opencode/agents 的提示詞產生 Claude Code 版本，讓測試規則只維護一份。

修改 .opencode/agents/unit-test*.md 後執行：python3 .claude/sync_unit_test_prompts.py
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NOTICE = "<!-- 由 .claude/sync_unit_test_prompts.py 產生，請改 .opencode/agents/{source} 後重新執行。 -->\n"

WORKER_HEADER = """---
name: unit-test
description: 只由 /unit-test 指令派工。在指定的獨立工作樹內完成單一 Java 型別測試，驗證後存成一個 commit。
model: haiku
permissionMode: dontAsk
tools: Read, Glob, Grep, Edit, Write, mcp__unit-test__read_unit_test_context, mcp__unit-test__validate_unit_test, mcp__unit-test__submit_unit_test
---
"""
ORCHESTRATOR_HEADER = """---
name: unit-test-orchestrator
description: 只由 /unit-test 指令啟動。用工具挑出最值得先測的 Java 型別，準備獨立工作樹，平行派給 unit-test 子代理，最後依功能建立 Draft PR。
model: inherit
permissionMode: dontAsk
tools: Read, Glob, Grep, Agent, mcp__unit-test__rank_unit_test_targets, mcp__unit-test__prepare_unit_test_workspaces, mcp__unit-test__publish_unit_test
---
"""

# (來源, 產出, 檔頭, 用語替換)
PROMPTS = (
    (
        "unit-test.md",
        ".claude/agents/unit-test.md",
        WORKER_HEADER,
        (
            ("文件或 OpenCode 設定", "文件或 OpenCode、Claude Code 設定"),
            ("不得使用 bash、Task、", "不得使用 Bash、Agent、"),
            ("使用內建 `edit`", "使用內建 `Write` 或 `Edit`"),
        ),
    ),
    (
        "unit-test-orchestrator.md",
        ".claude/agents/unit-test-orchestrator.md",
        ORCHESTRATOR_HEADER,
        (
            # 背景執行時，非互動模式不會等子代理完成。
            ("必須是 `unit-test`。", "必須是 `unit-test`，`run_in_background` 必須是 `false`。"),
            ("Task", "Agent"),
        ),
    ),
)


def render() -> dict[str, str]:
    rendered = {}
    for source, destination, header, replacements in PROMPTS:
        text = (ROOT / ".opencode/agents" / source).read_text(encoding="utf-8")
        body = text.split("---\n", 2)[2]
        for old, new in replacements:
            if old not in body:
                raise SystemExit(f"{source} 找不到「{old}」，請更新替換規則")
            body = body.replace(old, new)
        rendered[destination] = header + NOTICE.format(source=source) + body
    return rendered


if __name__ == "__main__":
    for destination, content in render().items():
        (ROOT / destination).write_text(content, encoding="utf-8")
