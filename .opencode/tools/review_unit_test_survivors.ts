import { tool } from "@opencode-ai/plugin"
import { runBackend } from "../lib/unit_test_backend"

export default tool({
  description:
    "逐項判斷突變測試沒抓到的改法。reviews 傳空陣列時只列出待判斷的項目；全部判斷完才能發布。",
  args: {
    run_id: tool.schema
      .string()
      .trim()
      .regex(/^[0-9a-f]{8}$/)
      .describe("prepare_unit_test_workspaces 回傳的 run_id"),
    reviews: tool.schema
      .array(
        tool.schema.object({
          target_class: tool.schema
            .string()
            .trim()
            .regex(/^[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+$/),
          id: tool.schema.string().trim().regex(/^M-[0-9]{2,}$/),
          verdict: tool.schema
            .enum(["no-effect", "spec-conflict", "rejected"])
            .describe(
              "no-effect：改了對外行為也沒差；spec-conflict：規格互相矛盾或和程式衝突；rejected：其實測得到，或理由不成立",
            ),
          reason: tool.schema
            .string()
            .trim()
            .min(10)
            .max(200)
            .describe("你自己查證後的具體理由，會放在 PR 最上方；rejected 時寫要補什麼測試"),
          evidence: tool.schema
            .array(
              tool.schema
                .string()
                .trim()
                .max(300)
                .regex(/^[^:#`\s][^:#`]*(:[0-9]+(-[0-9]+)?|#[A-Za-z_$][\w$]*)$/),
            )
            .min(1)
            .max(4)
            .describe("你查證的位置：程式寫 相對路徑#方法名稱，規格寫 相對路徑:行號"),
        }),
      )
      .max(200),
  },
  async execute(args, context) {
    return JSON.stringify(
      await runBackend("review_unit_test_survivors.py", context.worktree, args, context.abort),
    )
  },
})
