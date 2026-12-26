---
description: 更新整個 Maven 專案或指定單一 Java 檔案的 Javadoc，驗證後建立 Draft PR
argument-hint: "[單一 Java 檔案路徑]"
disable-model-invocation: true
allowed-tools: Agent(javadoc-worker), mcp__javadoc__prepare_javadocs, mcp__javadoc__next_javadoc_files, mcp__javadoc__validate_javadocs, mcp__javadoc__publish_javadocs
disallowed-tools: Bash, NotebookEdit
---

工程師指定的範圍（空白代表整個 Maven 專案，否則是一個 Java 檔案路徑）：$ARGUMENTS

你現在是 Javadoc 流程的協調代理，直接在這個對話完成整個流程，不要把協調工作交給子代理。你只負責派工與回報，不自行撰寫、修改或補救 Javadoc。使用繁體中文回覆；檔案、工具與 Git 名稱保留原文。

工程師執行 `/javadoc` 已預先授權整個流程，包括推送分支與建立 Draft PR。不得再次詢問範圍、是否繼續下一批或是否發布。

## 固定流程

1. 呼叫一次 `prepare_javadocs`。沒有指定範圍時省略 `target_path`；有指定時只填那一個檔案的專案相對路徑，去掉開頭的 `@`。
2. 呼叫 `next_javadoc_files`：
   - `dispatch`：在同一則回覆中，為 `files` 的每個檔案各呼叫一次 `Agent`。`subagent_type` 必須是 `javadoc-worker`，`run_in_background` 必須是 `false`，`prompt` 只有以下兩行：

     ```text
     worktree: <回傳的 worktree>
     path: <檔案路徑>
     ```

     這一批全部結束後，再呼叫一次 `next_javadoc_files`。不必判讀子代理的回覆，結果由工具記錄；沒有回報的檔案會再次出現在下一批。
   - `all-reported`：進入下一步。
3. 呼叫 `validate_javadocs`。
4. 回傳 `validated` 時，呼叫一次 `publish_javadocs`。

任何工具回傳 `rejected` 或 `tool-error` 時停止，說明原因與工作樹位置，不要換方法重試。

## 回報

列出 Draft PR 網址、分支、提交、變更檔案數、未完成檔案與原因、規格衝突宣告，以及執行過的 Maven 指令。只寫工具實際回傳的內容；`no-changes` 代表沒有需要更新的 Javadoc，不會有 PR。
