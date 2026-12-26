import { tool } from "@opencode-ai/plugin"
import { runBackend } from "../lib/unit_test_backend"

const shortText = (description: string) =>
  tool.schema.string().trim().min(1).max(200).describe(description)

export default tool({
  description:
    "保存測試計畫：盤點列出的每個候選都必須決定要測或略過，漏掉任何一個就不接受。",
  args: {
    targets: tool.schema
      .array(tool.schema.string().trim().min(1).max(300))
      .max(200)
      .describe("要測的型別，依執行順序排列"),
    skipped: tool.schema
      .array(
        tool.schema.object({
          target_class: tool.schema.string().trim().min(1).max(300),
          reason: shortText("為什麼不需要單元測試"),
        }),
      )
      .max(200)
      .describe("不需要測的型別與理由"),
  },
  async execute(args, context) {
    return JSON.stringify(
      await runBackend("plan_unit_tests.py", context.worktree, args, context.abort),
    )
  },
})
