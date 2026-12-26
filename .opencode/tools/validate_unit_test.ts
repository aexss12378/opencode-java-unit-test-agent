import { tool } from "@opencode-ai/plugin"
import path from "node:path"

type BackendResult = { status?: string; [key: string]: unknown }

async function runBackend(
  projectRoot: string,
  input: unknown,
  abort: AbortSignal,
): Promise<BackendResult> {
  const child = Bun.spawn(
    [
      "uv",
      "run",
      "--no-project",
      "python",
      path.join(import.meta.dir, "validate_unit_test.py"),
      "--repo",
      projectRoot,
    ],
    {
      cwd: projectRoot,
      env: {
        ...Bun.env,
        CI: "true",
        TERM: "dumb",
        PYTHONDONTWRITEBYTECODE: "1",
        UV_NO_PROGRESS: "1",
      },
      stdin: "pipe",
      stdout: "pipe",
      stderr: "pipe",
    },
  )
  child.stdin.write(JSON.stringify(input))
  child.stdin.end()
  let wasCancelled = abort.aborted
  const cancel = () => {
    wasCancelled = true
    child.kill("SIGTERM")
  }
  if (wasCancelled) cancel()
  else abort.addEventListener("abort", cancel, { once: true })
  let stdout: string
  let stderr: string
  let exitCode: number
  try {
    ;[stdout, stderr, exitCode] = await Promise.all([
      new Response(child.stdout).text(),
      new Response(child.stderr).text(),
      child.exited,
    ])
  } finally {
    abort.removeEventListener("abort", cancel)
  }
  try {
    return JSON.parse(stdout.trim()) as BackendResult
  } catch {
    return {
      status: wasCancelled ? "cancelled" : "tool-error",
      message: wasCancelled ? "工作已取消。" : "驗證工具沒有回傳有效 JSON",
      exit_code: exitCode,
      stderr: stderr.trim().slice(-4000),
    }
  }
}

const caseText = (description: string) =>
  tool.schema.string().trim().min(1).max(4000).describe(description)

export default tool({
  description:
    "在 prepare 建立的 detached worktree 中驗證單一 Java 型別測試檔，核對 Maven、Surefire、JaCoCo，並以突變測試確認測試抓得到錯誤。",
  args: {
    target_class: tool.schema
      .string()
      .trim()
      .regex(/^[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+$/),
    worktree: tool.schema
      .string()
      .trim()
      .regex(/^unit-test-worktrees\/[a-z0-9][a-z0-9-]*$/),
    test_cases: tool.schema
      .array(
        tool.schema.object({
          id: tool.schema.string().trim().regex(/^UT-[0-9]{3,}$/),
          scenario: caseText("測試情境、輸入與前置條件"),
          expected: caseText("可觀察的預期結果"),
          evidence: caseText("外部規格位置，或以「目前實作：」標示的行為依據"),
          rule_ids: tool.schema
            .array(tool.schema.string().trim().regex(/^R-[0-9]{2,}$/))
            .max(3)
            .optional()
            .describe("這個案例驗證任務單的哪幾條規則；沒有任務單時省略"),
        }),
      )
      .min(1)
      .max(100),
    rule_issues: tool.schema
      .array(
        tool.schema.object({
          rule_id: tool.schema.string().trim().regex(/^[RC]-[0-9]{2,}$/),
          kind: tool.schema
            .enum(["incorrect", "cannot-test"])
            .describe("incorrect：規則與規格或程式不符；cannot-test：單元測試做不到"),
          reason: tool.schema
            .string()
            .trim()
            .min(10)
            .max(200)
            .describe("具體理由，會列進 PR 給工程師決定"),
        }),
      )
      .max(100)
      .optional()
      .describe("沒有測試的規則與理由；不得用來略過能測的規則"),
  },
  async execute(args, context) {
    return JSON.stringify(
      await runBackend(context.worktree, args, context.abort),
    )
  },
})
