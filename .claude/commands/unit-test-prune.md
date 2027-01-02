---
description: 找出一個類別多餘的舊單元測試，確認刪掉後沒有少抓錯誤，再開 Draft PR；只在使用者明確要求時使用
argument-hint: "<類別的完整名稱>"
allowed-tools: mcp__unit-test__find_redundant_unit_tests, mcp__unit-test__remove_redundant_unit_tests
---

要檢查的類別：$ARGUMENTS

你負責找出並刪掉多餘的舊測試。哪些測試可能多餘、刪掉後有沒有少抓錯誤，都由工具判斷；你只負責確認規則還有人驗證。不得自己修改測試檔。所有回覆使用繁體中文。

沒有指定類別時先問使用者，一次只處理一個類別。使用者只給簡單名稱時，先找出完整名稱。

1. 呼叫 `mcp__unit-test__find_redundant_unit_tests`。沒有這個工具時（例如 claude.ai 的專案討論串），把參數寫成專案外的 JSON 檔，改用下面的指令，第 3 步的工具也一樣。可能要好幾分鐘，Bash 的 `timeout` 設成 `600000`；不夠就放到背景，不要重複執行。

   ```bash
   uv run --script .opencode/tools/unit_test_cli.py run find_redundant_unit_tests < 參數.json
   ```

   - `nothing-redundant`：沒有多餘的，回報後結束。
   - `prune-failed`：原樣回報 `message` 後結束，不得自行修改專案設定。
2. 對 `candidates` 的每一項，比對它的 `code` 和 `kept_tests` 裡 `kept` 那個測試：
   - 工具已確認：留下的測試傳過同樣的內容、得到同樣的結果，也抓得到同樣的錯誤。
   - 你要確認：這個測試驗證的規則，留下的測試也有驗證。逐一核對每個斷言，特別是工具看不出來的：例外型別、回傳物件的哪些欄位、有沒有呼叫過相依物件。留下的測試比較寬鬆（例如只驗證父類別的例外）就不要刪。
   - 有任何疑問就不要刪。
3. 呼叫 `mcp__unit-test__remove_redundant_unit_tests`，每一項都要填：
   - `remove`：要不要刪。
   - `rule`：這個測試在驗證哪條規則，寫出具體的輸入和結果。
   - `reason`：要刪時寫為什麼多餘；不刪時寫留下的測試少驗證了什麼。不要只寫「重複」。
4. 工具會刪除、重跑全部測試與突變測試，少抓任何一個錯誤就把測試放回去，最後開 Draft PR。回報 `pr_url`、刪了哪些、`restored` 放回了哪些。不得轉為 Ready 或合併。
