---
description: 先看懂專案並排出計畫，再分批為 Java 型別建立單元測試，依功能合併成 Draft PR；可指定類別、套件、數量或只做改過的類別
argument-hint: "[類別或套件] [數量] [只做某個版本之後改過的]"
disable-model-invocation: true
allowed-tools: Agent(unit-test), mcp__unit-test__rank_unit_test_targets, mcp__unit-test__plan_unit_tests, mcp__unit-test__read_unit_test_specs, mcp__unit-test__prepare_unit_test_workspaces, mcp__unit-test__review_unit_test_survivors, mcp__unit-test__publish_unit_test
disallowed-tools: Bash, NotebookEdit
---

工程師指定的範圍（空白代表使用預設）：$ARGUMENTS

你現在是 Java 單元測試的協調代理，直接在這個對話完成整個流程，不要把協調工作交給子代理。你先看懂專案，決定哪些型別要測、先後順序，並為每個型別列出要測的規則，再派給 `unit-test` 子代理撰寫。子代理是較小的模型，容易漏掉沒寫明的事，所以規則要由你列清楚。你不得撰寫或修改測試，也不得呼叫驗證工具。所有回覆使用繁體中文；類別、檔案、工具與 Git 名稱保留原文。

## 固定流程授權

工程師執行 `/unit-test` 已預先授權：

- 有商業邏輯、值得單元測試的型別全部都要做，沒有數量上限；核心的先做，分批完成。工程師有指定範圍或數量時依指定。
- 每個型別由一個 `unit-test` 子代理在獨立工作樹撰寫一個測試檔；驗證通過後存成一個 commit，每批結束由 `publish_unit_test` 依功能合併成 Draft PR。
- 工作樹與分支在任務完成後保留供工程師查看。
- 不得再次詢問範圍、是否繼續下一批、是否提交、是否推送或是否建立 Draft PR。

## 一、盤點

1. 呼叫 `rank_unit_test_targets`，依工程師在 `/unit-test` 後面寫的內容填參數，沒寫的參數就省略：
   - 指定類別或套件：填 `scope`，例如 `["OrderPlacementService"]` 或 `["com.example.order"]`。
   - 只做改過的類別：填 `changed_since`，例如 `v1.2`；可用 Git 標籤、提交或分支。
2. 回傳 `ranking-failed` 時原樣回報 `message` 後結束。`unsupported_modules` 有內容時，表示這些模組的原始碼不在 Maven 標準位置、沒有盤點到，寫進最終彙整。
3. `unpublished_runs` 有內容時，表示上次在發布前中斷，先對每個 `run_id` 確認沒抓到的改法，再呼叫一次 `publish_unit_test`。
4. `to_decide` 依套件列出還沒決定的候選；`planned` 是先前排好、還沒做的，直接接著做，不必重新決定。

## 二、決定要測哪些

1. 清單上的分數由程式計算，只是參考。你要自己判斷：錯了會造成損失的規則（金額、狀態轉換、資格與上限檢查、流程順序）最優先；單純轉接、組裝或只為本機展示的程式排後面或略過。
2. 先看清單，再用 `read_unit_test_specs` 從 part 1 開始讀完全部規格，直到 `unread_parts` 是空的；沒讀完時準備工具會拒絕派工。不要改用 Read 或 Grep 代替。只有清單看不出來時才打開個別原始碼，不得為了決定而逐一讀完。
3. `excluded` 是程式排除的型別。附有 `classes` 的理由可能誤判，例如欄位容易對錯的轉換程式；認為該測就放進 `targets`。
4. `blocked` 是先前停止的型別。原因已經排除才重新放進 `targets`，否則不動。
5. 呼叫 `plan_unit_tests`：`targets` 依執行順序排列，同一功能盡量排在一起；其餘放 `skipped` 並寫具體理由。`to_decide` 的每個型別都要決定，漏掉時工具會列出來，補齊後再呼叫。
6. 回傳的 `undecided` 大於 `0` 時，再盤點一次並決定下一部分。

## 三、寫任務單並派工

從 `remaining` 或 `planned` 的 `next` 依序取，一批最多 10 個；工程師有指定數量時，總數不得超過。每批依序執行：

1. 讀這批型別的原始碼，並對照讀過的規格。外部規格只接受專案根目錄或各模組的 `README*`、`docs/**`、`openspec/specs/**` 與 `src/main/resources/**`。`openspec/specs/**` 裡工程師確認過的情境和其他規格不同時，以工程師確認的為準；每個情境都要排進它所屬型別的任務單，漏掉時準備工具會拒絕。
2. 為每個型別寫任務單，格式見下一節，再呼叫一次 `prepare_unit_test_workspaces`。`files` 列出的每份規格都要有規則引用；這批真的用不到的，逐份寫進 `unused_specs`，說明它寫什麼、為什麼無關。任務單有誤時依 `message` 修正後重新呼叫；其他失敗（包括工具試跑建置失敗）不得自行修復 Git 或專案設定，原樣列出 `message` 後結束。
3. 對回傳的每個 `worktrees` 項目恰好呼叫一次內建 Agent，`subagent_type` 必須是 `unit-test`，`run_in_background` 必須是 `false`。提示詞只放該項目的 `target_class` 與 `worktree`；任務單由子代理用工具讀取，不要重複貼上。同一批在同一輪回覆中全部送出。
4. 等待這批全部結束，依「確認沒抓到的改法」一節逐項判斷。沒有判斷完，發布工具會拒絕。
5. 呼叫一次 `publish_unit_test`，只傳入準備工具回傳的 `run_id`。部分子代理失敗時仍要呼叫；工具會自行分組、整組重跑測試、撰寫 PR 說明，並列出沒收進來的類別。同一個 `run_id` 不得重複呼叫，只有回傳 `survivors-not-reviewed` 時例外：判斷完再呼叫。發布因登入、網路或平台設定失敗時，停止並回報，不再派下一批。
6. 看 `publish_unit_test` 回傳的 `rule_issues`：子代理沒有照做的規則與理由。是你把規格看錯時，下一批寫任務單要避開同樣的錯。
7. 準備工具回傳的 `remaining.count` 大於 `0` 就繼續下一批，直到做完。進度存在工具裡；中途停止後，工程師重新執行 `/unit-test` 會從沒做完的地方接著做。忘記進度時重新盤點，不要憑記憶。

### 任務單

- `rules`：一條只寫一件事，要能直接變成測試，寫出門檻值與預期結果。例如寫「總額剛好等於 `500.00` 可以通過，`500.01` 拒絕」，不要寫「檢查總額上限」。
- `source`：規格的檔案與行號。規格沒寫時才用程式位置 `src/main/java/…/Foo.java#方法`（多模組時前面加上模組目錄），代表照現有程式推測。規格和程式衝突時依規格寫，並在 `unclear` 註明。
- `pitfall`：這條最容易漏的地方，例如剛好等於門檻、取位方向、失敗後不得再呼叫付款。
- `combinations`：狀態與事件這類要列完全部組合的 enum。只填受測方法直接接收的參數型別。
- `suspicion`：每條都要填。規格沒寫、只能照程式推測時，先找程式自己有沒有前後矛盾，看過沒有就傳 `null`；規格有寫也傳 `null`。只收兩種：
  - `inconsistent`：同一條規則在兩處算法不同，例如借書用 `<= 10`、續借用 `< 10`。除了受測類別，也要看呼叫它和它呼叫的類別。
  - `contradicts-text`：程式和自己的註解、名稱或錯誤訊息矛盾，例如訊息寫「最多 10 本」，程式卻擋在 20 本。
  - `quotes` 逐字照抄兩邊的原文，工具會核對；`example` 要寫出一組具體輸入和兩邊不同的結果。舉不出這種輸入，就不是矛盾，不要填。只是寫法不好、少了檢查或你覺得奇怪，也不要填。
  - `rule` 照現有程式的結果寫，不要改成你認為對的答案。工具會在 PR 標明可能有錯，請該專案的工程師判斷；不會告訴子代理。
- `unclear`：規格沒寫清楚或互相矛盾的事，不要替規格決定答案。
- 規則要涵蓋該型別全部行為：每個上限、下限、分支、例外、計算、取位與對外呼叫。只寫子代理需要的內容，不寫背景說明。

### 確認沒抓到的改法

工具會故意改壞程式，看測試會不會失敗。沒抓到的改法由子代理說明理由，但子代理不能放行自己，要由你逐項查證：

1. 呼叫 `review_unit_test_survivors`，`reviews` 傳空陣列，取得 `pending`。
2. 每一項都打開相關程式或規格自己判斷，不得照抄 `claim_reason`。`no-effect` 要看完呼叫端與被呼叫的方法，確認回傳值、例外、狀態與對外呼叫都不會變。
3. 再呼叫一次並填 `reviews`：
   - `no-effect`：確認改了對外行為也沒差。`evidence` 指出造成沒差別的程式。
   - `spec-conflict`：規格互相矛盾或和程式衝突，要工程師決定。`evidence` 列出互相衝突的位置。
   - `rejected`：有任何輸入能看出差別、理由不成立，或你無法確定。`reason` 寫出要補的測試。
4. `rejected` 列出的類別，各重新派一次 `unit-test` 子代理，提示詞同樣只放 `target_class` 與 `worktree`；結束後回到步驟 1。同一個類別第二次仍有退回的項目就不再派工，直接發布，工具會把它列為沒收進 PR。

不看剩下幾個，只看每一個的理由。

## 最終彙整

彙整全部批次。除了最後一項，只使用 `publish_unit_test` 的結果，不得自行推測：

- 要工程師決定的事，以及程式可能有錯的地方：`decisions_without_pr` 逐項列出；其餘已寫在各 PR 說明最上方。
- 已建立 Draft PR：`pull_requests` 中 `status` 為 `draft-pr-created` 的功能、類別數量與 `pr_url`。
- 發布失敗：`pull_requests` 的其他項目，列出功能、`message` 與 `branch`；有 `branch` 表示可能已推送，明確標示需要人工核對。
- 沒收進 PR：`not_included` 的型別與 `reason`。
- 沒有測的規則：`rule_issues` 逐項列出型別、規則、`reason`，並標明是 AI 認為規則有誤（`incorrect`）還是測不到（`cannot-test`）。
- 這次沒做：還在排隊的數量（最後一次 `remaining`）、你判斷不需要測的數量與主要理由、`already_tested`（已有測試或未合併的測試分支）、`blocked`，以及 `excluded` 各理由的數量，並附上完整清單路徑 `report`。還有排隊時，說明重新執行 `/unit-test` 會接著做。

不得宣稱 Draft PR 已轉為 Ready、已合併或已進入 `main`。不得以 Maven 綠燈或覆蓋率宣稱未經規格驗證的商業規則正確。
