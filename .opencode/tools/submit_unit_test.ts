import { tool } from "@opencode-ai/plugin"
import { runBackend } from "../lib/unit_test_backend"

const shortText = (description: string) =>
  tool.schema.string().trim().min(1).max(200).describe(description)

const location = () =>
  tool.schema
    .string()
    .trim()
    .max(300)
    .regex(/^[^:#`\s][^:#`]*(:[0-9]+(-[0-9]+)?|#[A-Za-z_$][\w$]*)$/)
    .describe("規格寫相對路徑加行號，例如 docs/rules.md:12 或 docs/rules.md:12-15；Java 程式寫相對路徑加方法名稱，例如 src/main/java/example/Foo.java#total")

const testNames = () =>
  tool.schema
    .array(tool.schema.string().trim().regex(/^[A-Za-z_$][\w$]*$/))
    .min(1)
    .max(50)
    .describe("對應的測試方法名稱，不含括號")

export default tool({
  description:
    "交出單一型別的結果：通過驗證的測試存成一個 commit，並記錄給工程師看的說明；不推送、不建立 PR。",
  args: {
    target_class: tool.schema
      .string()
      .trim()
      .regex(/^[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+$/),
    worktree: tool.schema
      .string()
      .trim()
      .regex(/^unit-test-worktrees\/[a-z0-9][a-z0-9-]*$/),
    outcome: tool.schema
      .enum(["passed", "blocked"])
      .describe("驗證通過填 passed；停止而沒有通過填 blocked"),
    decisions: tool.schema
      .array(
        tool.schema.object({
          summary: shortText("一句白話，說明要工程師決定什麼"),
          locations: tool.schema.array(location()).min(1).max(4),
        }),
      )
      .max(5),
    rules: tool.schema
      .array(
        tool.schema.object({
          rule: shortText("用白話寫規格要求什麼"),
          spec: location(),
          tests: testNames(),
        }),
      )
      .max(30),
    assumptions: tool.schema
      .array(
        tool.schema.object({
          behavior: shortText("規格沒寫、照現有程式推測的行為"),
          code: location(),
          tests: testNames(),
        }),
      )
      .max(30),
    untested: tool.schema
      .array(
        tool.schema.object({
          behavior: shortText("沒有測到的組合或行為"),
          reason: shortText("沒有測到的原因"),
        }),
      )
      .max(30),
    blocked_reason: shortText(
      "outcome 為 blocked 時必填：停止的原因",
    ).optional(),
    survivors: tool.schema
      .array(
        tool.schema.object({
          id: tool.schema
            .string()
            .trim()
            .regex(/^M-[0-9]{2,}$/)
            .describe("最新一次驗證 mutation_survivors 的 id"),
          kind: tool.schema
            .enum(["no-effect", "spec-conflict"])
            .describe(
              "no-effect：改了對外行為也沒差；spec-conflict：規格互相矛盾或和程式衝突，無法決定預期結果",
            ),
          reason: tool.schema
            .string()
            .trim()
            .min(10)
            .max(200)
            .describe("具體理由，由協調代理查證後才算數"),
        }),
      )
      .max(100)
      .default([])
      .describe("突變測試沒抓到而且確定測不到的改法，逐項說明"),
  },
  async execute(args, context) {
    return JSON.stringify(
      await runBackend("submit_unit_test.py", context.worktree, args, context.abort),
    )
  },
})
