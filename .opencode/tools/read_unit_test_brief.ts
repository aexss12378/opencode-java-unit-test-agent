import { tool } from "@opencode-ai/plugin"
import { runBackend } from "../lib/unit_test_backend"

const className = () =>
  tool.schema
    .string()
    .trim()
    .regex(/^[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+$/)

export default tool({
  description:
    "讀取任務單的一批規則；batches 是總批數，全部讀完才算看完任務單。",
  args: {
    target_class: className(),
    worktree: tool.schema
      .string()
      .trim()
      .regex(/^unit-test-worktrees\/[a-z0-9][a-z0-9-]*$/),
    batch: tool.schema.number().int().min(1).describe("第幾批，從 1 開始"),
  },
  async execute(args, context) {
    return JSON.stringify(
      await runBackend("read_unit_test_brief.py", context.worktree, args, context.abort),
    )
  },
})
