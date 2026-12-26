import { tool } from "@opencode-ai/plugin"
import { runBackend } from "../lib/unit_test_backend"

export default tool({
  description:
    "盤點正式 Java 型別：列出還沒決定要不要測的候選與程式算的參考分數，以及先前計畫的進度；不呼叫模型、不修改專案。",
  args: {
    scope: tool.schema
      .array(tool.schema.string().trim().min(1))
      .max(50)
      .optional()
      .describe("只處理這些類別或套件；可用簡單名稱或完整名稱。省略代表整個專案"),
    changed_since: tool.schema
      .string()
      .trim()
      .min(1)
      .optional()
      .describe("只處理從這個 Git 分支、標籤或提交之後改過的類別"),
  },
  async execute(args, context) {
    return JSON.stringify(
      await runBackend(
        "rank_unit_test_targets.py",
        context.worktree,
        args,
        context.abort,
        true,
      ),
    )
  },
})
