"""確認 unit-test 子代理不必載入 Skill，就能在系統提示詞拿到測試設計規則。"""

from __future__ import annotations

import re
import unittest
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, ROUND_UP, Decimal
from pathlib import Path

AGENT = Path(__file__).resolve().parents[2] / ".claude/agents/unit-test.md"
ROUNDING = {
    "HALF_UP": ROUND_HALF_UP,
    "HALF_EVEN": ROUND_HALF_EVEN,
    "DOWN": ROUND_DOWN,
    "UP": ROUND_UP,
}


class UnitTestAgentPromptTest(unittest.TestCase):
    def setUp(self) -> None:
        _, self.frontmatter, self.body = AGENT.read_text(encoding="utf-8").split(
            "---\n", 2
        )

    def test_design_rules_are_inline_when_skill_is_unavailable(self) -> None:
        self.assertNotIn("Skill", self.frontmatter)
        self.assertNotIn("skills:", self.frontmatter)
        for heading in (
            "## 測試值怎麼選",
            "### 四捨五入與小數位數",
            "### 可列舉的組合",
            "### 斷言與 Mockito",
            "### 呼叫驗證工具前的自我檢查",
        ):
            self.assertIn(heading, self.body)

    def test_untested_combinations_must_be_reported(self) -> None:
        rules, _, report = self.body.partition("## 交出結果的寫法")
        self.assertIn("列入 `submit_unit_test` 的 `untested`", rules)
        self.assertIn("兩種情況都必須呼叫", rules)
        self.assertIn("| `untested` |", report)

    def test_rounding_examples_are_correct_and_pin_down_the_mode(self) -> None:
        rows = re.findall(r"^\| `([A-Z_]+)`[^|]*\| (.+) \|$", self.body, re.MULTILINE)
        self.assertEqual({mode for mode, _ in rows}, set(ROUNDING))
        for mode, cell in rows:
            examples = [
                (Decimal(raw), Decimal(expected))
                for raw, expected in re.findall(r"`([\d.]+)` → `([\d.]+)`", cell)
            ]
            self.assertEqual(len(examples), 2)
            matching = {
                name
                for name, rounding in ROUNDING.items()
                if all(
                    raw.quantize(Decimal("0.01"), rounding) == expected
                    for raw, expected in examples
                )
            }
            self.assertEqual(matching, {mode})


if __name__ == "__main__":
    unittest.main()
