---
description: 在 claude.ai 的專案討論串裡，替 Java 型別建立單元測試並開 Draft PR；只在使用者明確要求執行時使用。一般的 Claude Code 對話請用 /unit-test
argument-hint: "[類別或套件] [數量] [只做某個版本之後改過的]"
---

使用者指定的範圍（空白代表使用預設）：$ARGUMENTS

專案討論串不會載入這個儲存庫的 MCP 工具和 hook，所以 `/unit-test` 在這裡不能用。這個流程改用一般指令執行同一套工具，檢查內容完全相同。

先讀完 `.claude/commands/unit-test.md`，照它盤點、決定、寫任務單、派工、確認沒抓到的改法、發布與彙整。只有下列幾點不同；兩邊衝突時以這裡為準。你可以用 Bash，但只能用來執行下面的指令，不得用它修改測試、`.git` 裡的紀錄或專案設定。

## 協調工具

把 `mcp__unit-test__<工具>` 換成下面的指令，參數寫成 JSON 檔案（放在專案外的暫存目錄）再傳入：

```bash
uv run --script .opencode/tools/unit_test_cli.py run <工具> < 參數.json
```

- 沒有參數時傳 `{}`。`status` 是 `failed` 或參數格式錯誤時，依 `message` 修正。
- 準備、驗證與發布會執行 Maven，可能超過兩分鐘。Bash 的 `timeout` 設成 `600000`，還是不夠就放到背景執行，等完成通知，不要重複呼叫。
- 盤點會先核對程式是不是遠端的最新版，不是就停止。更新後再重新盤點，不得略過。
- 缺少專案宣告的 JDK 時，工具會停止並說明。安裝後用 `git config opencode.javaHome <路徑>` 指定，不得修改 `pom.xml`。

## 派工與驗證

子代理只能讀寫檔案，不能執行指令，也不能自己宣布通過。每個型別照這個循環：

1. 準備工具回傳的每個 `worktrees` 項目都有 `prompt`。用 Agent 派工，`subagent_type` 是 `unit-test`，提示詞照抄 `prompt`，不要增減。
2. 子代理結束回合後，執行 `uv run --script .opencode/tools/unit_test_cli.py round <worktree>`。它會代為執行子代理要求的驗證或提交，把完整結果寫成檔案，只回傳狀態給你。
3. 依回傳的 `next` 處理：
   - `continue`：用 SendMessage 把 `prompt` 原樣傳給同一個子代理，結束後回到步驟 2。兩個呼叫放在同一則回覆，SendMessage 在前、步驟 2 的指令在後，中間不用等，也不用轉述子代理的回報。沒有 SendMessage 時，重新派一個 `unit-test` 子代理，提示詞是原本的 `prompt` 加上這次的 `prompt`；進度都在檔案裡。
   - `done`：這個型別結束。
   - `stop`：停止這個型別，原樣回報 `message`。
4. 不要自己打開完整結果，也不要替子代理修改測試或請求檔。

突變測試的理由被你退回時，先執行 `uv run --script .opencode/tools/unit_test_cli.py packet <worktree>` 更新任務單檔案，再用它回傳的 `prompt` 重新派工。

## 彙整

另外寫明這次在專案討論串執行：子代理的寫入範圍沒有 hook 限制，改由每一輪檢查主專案和工作樹有沒有多出變更。
