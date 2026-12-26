import path from "node:path"

type BackendResult = { status?: string; [key: string]: unknown }

/**
 * 執行 .opencode/tools 的 Python 工具並回傳 JSON；取消時會通知 Python 自行收尾。
 * 工具檔頭有宣告相依套件（例如 tree-sitter）時，inlineDependencies 要傳 true。
 */
export async function runBackend(
  script: string,
  projectRoot: string,
  input: unknown,
  abort: AbortSignal,
  inlineDependencies = false,
): Promise<BackendResult> {
  const child = Bun.spawn(
    [
      "uv",
      "run",
      ...(inlineDependencies ? ["--script"] : ["--no-project", "python"]),
      path.join(import.meta.dir, "../tools", script),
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
      message: wasCancelled ? "工作已取消。" : `${script} 沒有回傳有效 JSON`,
      exit_code: exitCode,
      stderr: stderr.trim().slice(-4000),
    }
  }
}
