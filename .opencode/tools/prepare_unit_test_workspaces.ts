import { tool } from "@opencode-ai/plugin"
import { runBackend } from "../lib/unit_test_backend"

const shortText = (description: string) =>
  tool.schema.string().trim().min(1).max(200).describe(description)

const className = () =>
  tool.schema
    .string()
    .trim()
    .regex(/^[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+$/)

const rule = () =>
  tool.schema.object({
    rule: shortText("一條要測的規則，寫出門檻值與預期結果"),
    source: tool.schema
      .string()
      .trim()
      .max(300)
      .regex(/^[^:#`\s][^:#`]*(:[0-9]+(-[0-9]+)?|#[A-Za-z_$][\w$]*)$/)
      .describe(
        "規格寫相對路徑加行號，例如 docs/rules.md:12；規格沒寫時才用程式位置，例如 src/main/java/example/Foo.java#total",
      ),
    pitfall: shortText("這條最容易漏的地方；沒有就省略").optional(),
    combinations: tool.schema
      .array(className())
      .max(4)
      .optional()
      .describe(
        "要列完全部交叉組合的 enum 完整名稱，必須是受測方法直接接收的參數，可重複；沒有就省略",
      ),
  })

export default tool({
  description:
    "為計畫中的一批目標各建立一個 detached Git worktree，並存入任務單；不建立分支、不驗證或發布測試。",
  args: {
    targets: tool.schema
      .array(
        tool.schema.object({
          target_class: className(),
          brief: tool.schema.object({
            specs: tool.schema
              .array(tool.schema.string().trim().min(1).max(300))
              .max(10)
              .describe("適用的規格檔相對路徑；沒有就傳空陣列"),
            rules: tool.schema.array(rule()).min(1).max(40),
            unclear: tool.schema
              .array(shortText("規格沒寫清楚或互相矛盾的事"))
              .max(10)
              .describe("沒有就傳空陣列"),
          }),
        }),
      )
      .min(1)
      .max(10),
  },
  async execute(args, context) {
    return JSON.stringify(
      await runBackend("prepare_unit_test_workspaces.py", context.worktree, args, context.abort),
    )
  },
})
