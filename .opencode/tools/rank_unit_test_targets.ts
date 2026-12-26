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
      "--script",
      path.join(import.meta.dir, "rank_unit_test_targets.py"),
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
      message: wasCancelled ? "工作已取消。" : "排序工具沒有回傳有效 JSON",
      exit_code: exitCode,
      stderr: stderr.trim().slice(-4000),
    }
  }
}

export default tool({
  description:
    "掃描正式 Java 型別，依判斷、拒絕、計算等程式內容排出最值得先測的型別，並列出略過的數量與理由；不呼叫模型、不修改專案。",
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
    limit: tool.schema
      .number()
      .int()
      .min(1)
      .max(50)
      .optional()
      .describe("最多處理幾個，預設 5；直接指定的類別不受限制"),
  },
  async execute(args, context) {
    return JSON.stringify(
      await runBackend(context.worktree, args, context.abort),
    )
  },
})
