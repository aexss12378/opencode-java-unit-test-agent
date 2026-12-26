import { tool } from "@opencode-ai/plugin"
import { runBackend } from "../lib/unit_test_backend"

export default tool({
  description:
    "全部子代理結束後呼叫一次：把通過驗證的提交依功能合併，整組重跑測試，再各建立一個 Draft PR（GitLab 為 Draft MR）；不會轉為 Ready、合併或清理 worktree。",
  args: {
    run_id: tool.schema
      .string()
      .trim()
      .regex(/^[0-9a-f]{8}$/)
      .describe("prepare_unit_test_workspaces 回傳的 run_id"),
  },
  async execute(args, context) {
    return JSON.stringify(
      await runBackend("publish_unit_test.py", context.worktree, args, context.abort),
    )
  },
})
