# 企業訂單平台測試專案

這是一個可直接啟動的 Spring Boot 訂單平台，用來評估單元測試是否能處理企業系統常見的規格密度與協作者互動，而不是只追求測試數量或涵蓋率。

## 業務流程

- `POST /api/quotes`：計算折扣、稅額、運費與訂單總額。
- `POST /api/checkouts`：保留庫存並建立付款期限。
- `POST /api/order-placements`：執行輸入驗證、冪等檢查、風險分流、庫存保留、付款授權、失敗補償與結果保存。
- `OrderLifecyclePolicy`：管理訂單從草稿、待付款、確認、出貨到終止狀態的合法轉移。

## 專案分層

專案採用 Spring Boot 企業專案常見的依功能分套件，再於功能內分層。根套件只保留 `EnterpriseOrderApplication` 啟動類別：

- `common/api`：共用 API 錯誤格式與例外轉換。
- `checkout/controller`、`dto`、`model`、`service`、`port`、`infra`：結帳與庫存保留流程。
- `pricing/controller`、`dto`、`service`、`calculator`、`policy`、`config`：報價、折扣、稅額、運費與付款期限。
- `customer/service`：顧客標籤行為。
- `order/controller`：HTTP 狀態與回應轉換。
- `order/service`：風險、庫存、付款、補償與冪等流程。
- `order/dao`：訂單放行結果的資料存取介面與 JPA 實作。
- `order/entity`：資料庫實體。
- `order/dto`：API 請求與回應資料。
- `order/vo`：`OrderId`、`IdempotencyKey` 與 `Money` 等具有不變條件的值物件。
- `order/mapper`：API、領域結果與資料庫實體之間的轉換。
- `order/util`：產生冪等請求指紋的純函式工具。
- `order/config`、`order/exception`、`order/port`、`order/infra`：設定、例外與外部服務邊界。

冪等結果使用 Spring Data JPA 寫入 H2。付款權杖只參與 SHA-256 請求指紋計算，不會寫入資料庫。

## 權威規格

- `docs/pricing-rules.md`：折扣計算與取位。
- `docs/order-placement-rules.md`：訂單放行、冪等、風險、庫存、付款與補償。
- `docs/order-lifecycle-rules.md`：訂單狀態轉移與付款期限。
- 公開 API 的 Javadoc：類別或方法特有的可觀察行為。
- Bean Validation 註記與 `src/main/resources/application.yml`：輸入限制與部署設定值。

正式原始碼只用來理解介面與流程。若實作、既有測試與上述權威規格衝突，以權威規格為準。

## 技術條件

- Java 17
- Spring Boot 3
- Maven Wrapper
- Spring Data JPA、H2
- JUnit 5、Mockito、AssertJ

```bash
./mvnw spring-boot:run
```

應用程式預設監聽 `8080`，可透過 `server.port` 覆寫。

## 以 Claude Code 建立單元測試

需要先安裝 `python3` 和 [`uv`](https://docs.astral.sh/uv/)。

1. 確認目前位於乾淨的 `main`，而且本機 `main`、追蹤分支及遠端 SHA 完全一致。
2. 在專案根目錄執行 `claude`，第一次會詢問是否信任這個專案，以及是否啟用 `.mcp.json` 裡的 `unit-test` 工具，兩者都要同意。
3. 輸入：

```text
/unit-test
```

分成兩層 AI：協調代理先看懂專案、決定要測什麼，再分批派給 `unit-test` 子代理寫測試。

1. **盤點**：`rank_unit_test_targets` 工具掃描 `src/main/java`，每個候選型別只留一行摘要，不呼叫模型，也不會把整個專案的原始碼交給 AI。
2. **決定**：協調代理看清單和規格文件，需要時才打開個別原始碼，決定哪些要測、先後順序，以及哪些不用測和理由。沒有數量上限，核心的先做。漏掉任何一個候選，`plan_unit_tests` 工具就不接受。
3. **寫任務單**：每個型別一張，列出要測的規則、出處和容易漏的地方。工具會核對出處真的存在、替規則編號，並存在子代理改不到的地方。
4. **派工**：一批最多 10 個型別，做完一批才派下一批。子代理一次只拿到 5 條規則，並要自己對照規格，不能照單全收。

中途停止沒關係，進度由工具記錄，重新執行 `/unit-test` 會從沒做完的地方接著做；測試寫好但還沒開 PR 的也會補開。同一個型別派出兩次都沒有回報就列為停止，不會無限重派。型別的原始碼改過後，原本的決定失效，會重新判斷。

可以在指令後面用白話指定範圍：

```text
/unit-test OrderPlacementService         只做這個類別
/unit-test com.example.order 做 10 個    只做這個套件，最多 10 個
/unit-test 只做 v1.2 之後改過的類別      v1.2 可換成任何 Git 標籤、提交或分支
```

清單附的分數由程式依內容計算，不看類別名稱，只給協調代理參考：

- 判斷、拒絕（丟出例外）與計算各 2 分，界線比較、狀態改變與空值檢查各 1 分；每多一個型別使用它，加 5%，最多加 50%。
- HTTP、設定值與轉接層套件（例如 `infra`、`dao`、`web`）的分數打對折，直接存取資料庫的類別只算四分之一。
- 純介面、只有常數或資料的型別、設定類別與 Spring Data repository 會先排除，協調代理認為誤判時可以加回來。repository 的查詢要接資料庫才測得到，應該用整合測試。
- 已有同名測試，或測試還在未合併分支的型別預設不重做；直接指定類別，或指定只做改過的類別時不受此限。

每個型別的狀態和理由（排隊中、已完成、停止、不用測、排除）都在這份清單：

```bash
cat "$(git rev-parse --git-common-dir)/opencode-unit-test-plan.md"
```

### 兩層用不同的模型

協調代理要判斷和寫任務單，適合較強的模型；子代理照任務單寫，可用較小的模型。

模型寫在 `.claude/agents/unit-test-orchestrator.md` 與 `.claude/agents/unit-test.md` 開頭的 `model`，可填 `inherit`（沿用主對話的模型）、`opus`、`sonnet`、`haiku`、`fable` 或完整模型名稱。目前協調代理沿用主對話的模型，子代理用 Haiku。Claude Code 只正式支援 Claude 模型。

要比較任務單有沒有幫助時，開啟 Claude Code 前設定環境變數 `UNIT_TEST_BRIEF=off`，子代理就只會拿到規格檔位置，拿不到規則清單。

### 驗證與發布

`.opencode/tools` 的 Python 工具由 `unit_test_mcp.py` 包成 MCP 給 Claude Code 使用。子代理只能修改 `unit-test-worktrees/*/src/test/**`，也不能執行 shell，由 `.claude/hooks/unit_test_guard.py` 強制限制。

每個型別都在獨立的 Git worktree 寫測試、各自驗證，通過後存成一個 commit。每批結束後，發布工具依功能合併成 Draft PR，不會一個類別開一個 PR：

1. **分組**：先看套件，例如 `order.service` 和 `order.dao` 都算 `order`。最外層就是 `controller`、`service`、`dao` 這類分層時，改看類別名稱開頭，例如 `OrderService` 和 `OrderDao` 同一組。仍分不出來的放在「其他」。
2. **上限**：一個 PR 預設最多 10 個類別，超過就拆成多個。開啟 Claude Code 前設定環境變數 `UNIT_TEST_MAX_CLASSES_PER_PR` 可調整。
3. **整組重跑**：合併後再一起跑一次。放在一起才失敗的類別會移出，其餘重跑通過才開 PR。
4. **沒通過的類別**不會收進 PR，但會列出原因，不影響其他類別。

PR 說明依序列出：要工程師決定的事、測了哪些規則（附規格位置和測試名稱）、規格沒寫而照現有程式推測的行為、突變測試結果、沒有測到的部分。前三項由子代理填寫，工具會核對檔案、行號與測試方法真的存在，而且每個執行過的測試都有交代，但無法判斷文字說得對不對；數字和結果都由工具產生。

驗證除了要求測試全部通過、行覆蓋率至少 80%，還會做突變測試：逐一改壞受測類別的一小段程式（例如把 `<` 改成 `<=`、把四捨五入改成捨去），再執行候選測試。只要有任何一種改法沒被測試抓到，就要補測試，或逐項說明理由（見下方），並把行號、改法與補強方向回報給子代理。改壞的版本只存在暫存目錄，不會動到正式原始碼。突變測試只用 JDK 與專案既有的 JUnit 4 或 JUnit 5（以上），不需要另外安裝套件；目前不支援 TestNG 與 Spock。受測類別可以使用 Lombok，Lombok 產生的程式碼不會被改壞；其他會直接改寫受測類別的註解處理器不支援。

驗證工具也會核對任務單，不靠子代理自己回報：

- **每條規則都要有測試**：子代理以 `rule_ids` 標出每個案例驗證哪些規則，工具確認該案例真的有執行。漏掉時不跑 Maven，只回傳漏掉的規則。
- **可列舉的組合要測完**：工具記錄測試實際傳給受測方法的 `enum` 與 `boolean` 參數，再和全部組合比對。任務單有指定組合時以任務單為準；其他有兩個以上這類參數的方法會自動核對。
- **不能默默略過**：規則有誤或做不到時，必須附理由。這些規則不算通過，會列在 PR 最上方由工程師決定。測試失敗後被改過的預期結果也會列在同一處。

核對不到的情況：包在物件裡的 `enum`、物件自己的狀態、時間等其他條件，以及超過 200 組的組合；任務單有指定時會寫進 PR。工具只能證明「有測到」，無法保證預期結果符合規格。任務單放在工作樹的 Git 目錄，子代理的編輯權限碰不到；但候選測試不是在沙箱裡執行，惡意的測試程式仍可能改到。

候選測試是 AI 寫的程式，驗證時會實際執行。驗證工具只傳入 Maven 與 JVM 需要的環境變數（`PATH`、`HOME`、`JAVA_HOME`、`MAVEN_OPTS`、proxy 等），其他變數不會傳入，包括 `GH_TOKEN` 這類發布憑證。私有套件庫若靠環境變數提供帳密，可用 `UNIT_TEST_ENV_PASSTHROUGH=變數一,變數二` 額外放行，但測試程式也會讀得到。

**這不是沙箱。** 測試程式仍以你的帳號執行，讀得到你有權限的檔案（包括 `~/.m2/settings.xml` 與 `gh` 等工具的登入檔），也能連上網路。proxy 網址或 `MAVEN_OPTS` 裡如果寫了密碼，同樣讀得到。需要隔離時，請在沒有憑證的容器或虛擬機器內執行。

子代理用 `read_unit_test_context` 讀正式原始碼，不能直接開檔。這個工具以 tree-sitter 解析 Java：受測類別和它的父類別給全文；相依類別保留建構子、欄位、列舉值、註記，以及受測類別會執行到的方法，其他公開方法只留簽名。被省略的內容可用同一個工具補讀。要比較精簡的效果時，開啟 Claude Code 前設定環境變數 `UNIT_TEST_CONTEXT=full`，同一批類別就會全部給全文（預設是 `compact`）。每次讀取的模式、大小與補讀內容（`omitted`）都有紀錄：

```bash
cat "$(git -C unit-test-worktrees/<名稱> rev-parse --absolute-git-dir)/opencode-unit-test-context.jsonl"
```

有些改法任何測試都抓不到。放不放行看理由，不看剩下幾個：

1. **子代理逐項說明**：只接受兩種理由，「改了對外行為也沒差」（`no-effect`），或「規格互相矛盾或和程式衝突，不知道哪個才對」（`spec-conflict`）。漏掉任何一項就不能提交。
2. **協調代理逐項查證**：用只有它能呼叫的 `review_unit_test_survivors`，附上自己的理由與查證位置。理由不成立就退回，子代理必須改測試並重新驗證。
3. **發布工具把關**：還有任何一項沒判斷，整批都不發布；被退回而沒補好的類別不收進 PR。
4. **列在 PR 最上方**：規格矛盾列為要工程師決定的事，「改了也沒差」另外列出理由與位置。

工具只能確認每一項都有理由、位置存在，而且測試在確認後沒有改過；理由對不對是 AI 的判斷，仍要人看。

發布工具會核對驗證紀錄：最新一次驗證必須通過（或只剩已說明的改法），而且測試檔之後沒有改過，否則不會提交；合併成 PR 前會再核對一次。每個案例編號也必須標在實際執行過的測試方法旁。

每個工作樹最多驗證 10 次，由驗證工具計數，達到上限後不再執行 Maven，子代理會停止並回報。開啟 Claude Code 前設定環境變數 `UNIT_TEST_MAX_ATTEMPTS` 可調整上限。每次驗證的輪數、狀態、耗時、覆蓋率與突變測試結果都記錄在該工作樹的 Git 目錄，移除工作樹時會一併刪除。

執行測試之前，驗證工具會先用 [PMD](https://pmd.github.io/) 和固定規則檢查這一支測試檔，不檢查專案原有的程式。規則由程式判斷，不靠 AI 自己記得；違反時只回傳規則、行號和一句修法。`@SuppressWarnings` 和 `// NOPMD` 不能關掉檢查。

| 規則 | 擋下的寫法 |
| --- | --- |
| `ThreadSleep` | 等待真實時間 |
| `CurrentTime`、`RandomValue` | 讀取目前時間、使用沒有固定種子的隨機值 |
| `ExternalResource` | 碰檔案、網路、資料庫或外部程式 |
| `SpringContext` | 啟動 Spring 或 Testcontainers |
| `TestOrder` | 指定測試執行順序 |
| `SwallowedException` | 用 catch 吃掉例外，沒丟出例外也通過 |
| `ConditionalAssertion` | 斷言放在 `if` 或 `ifPresent` 裡，可能沒執行 |
| `BroadException` | 只預期 `Exception` 或 `RuntimeException` |
| `NeverWithConcreteArguments` | `verify(..., never())` 只檢查某一組參數 |
| `MockedTarget`、`MockedValue` | 把受測類別，或字串、數字、時間、集合換成替身 |
| `InjectMocks` | 使用 `@InjectMocks` |

受測類別本身就讀取目前時間、使用隨機值、等待、碰外部資源、丟出廣泛的例外，或以欄位注入相依物件時，對應的規則會自動放寬。規則和理由都寫在 `.opencode/tools/lint/ruleset.xml`。PMD 由專案自己的 Maven 下載（第一次約 15 MB），不會加進專案的 `pom.xml`。

驗證工具也會擋下幾種偷懶做法：跳過測試（`@Disabled` 等）、刪掉先前驗證過的案例、沒有斷言、斷言永遠成立、只檢查非 null，以及攔截斷言錯誤。工具只看得出斷言有沒有作用，看不出預期值是否符合規格，這點仍需人工審查。

回傳給 AI 的內容預設經過精簡：去除 Maven 固定說明文字與重複錯誤、合併同一原因的失敗，並限制長度，省略時會註明數量。設定 `UNIT_TEST_FEEDBACK=full` 可改回完整內容。下載或網路問題由工具自動重試 2 次，不計入修正次數。

不論哪種模式，每次驗證的完整結果、當時的測試檔與 Surefire 報告都存在同一個 Git 目錄的 `opencode-unit-test-output/<序號>/`，Maven 失敗時另存 `maven.log`。查看紀錄：

```bash
cat "$(git -C unit-test-worktrees/<名稱> rev-parse --absolute-git-dir)/opencode-unit-test-validations.jsonl"
```

驗證時的調整只寫在用完就刪的暫存 pom，不會修改專案的 `pom.xml`：專案沒有啟用 JaCoCo 時自動補上；專案有 Groovy 測試（GMavenPlus）時略過不編譯。專案的 `.gitignore` 沒有排除 `unit-test-worktrees/` 時，準備工具會改寫本機的 `.git/info/exclude`，不會動到 `.gitignore`。

有外部規格時以規格為準；沒有時依目前可觀察行為建立測試，但不得宣稱已驗證商業規則。外部規格彼此矛盾或與實作衝突時停止該型別並回報。流程不會自行合併 PR，所有工作樹都會保留供工程師檢查。

## 規格沒寫清楚時，先問工程師

規格有漏洞時，AI 只能照現有程式推測，測試就抓不到程式本身的錯。先在 Claude Code 執行：

```text
/unit-test-spec OrderPlacementService
```

AI 會比對規格和程式，把沒寫清楚的地方整理成具體情境，一題一題問，例如：

```text
假設訂單總額剛好等於上限，當送出訂單，結果應該是什麼？（之後約還有 3 題）
為什麼問：只寫「不得超過上限」，沒寫剛好等於算不算
AI 讀到程式現在的結果：訂單通過（OrderPlacementService.place）

  ◯ 訂單通過
  ◯ 訂單被拒絕
  ◯ 以上都不對，我自己寫
  ◯ 不確定，先不寫進規格
```

回答會寫成 [OpenSpec](https://github.com/Fission-AI/OpenSpec) 格式的情境，存在 `openspec/specs/<功能>/spec.md`，不需要安裝 OpenSpec。按 `Esc` 可以隨時停止，已回答的會留下。看過差異並提交後，再執行 `/unit-test`；工程師確認過的情境和其他規格不同時，以確認過的為準。

由程式強制的部分：

- **AI 不能代答**：答案由 Claude Code 的表單直接交給工具，寫進規格的文字也由工具組成。這個代理沒有修改檔案的權限。唯一例外是你自己設定了會自動回答表單的 `Elicitation` hook。
- **沒回答就不寫**：選「不確定」或中途停止，規格都不會改。
- **不同答案要有不同結果**：選項都一樣的題目會被退回，不會拿來問人；同一個情境也不會再問一次。
- **確認過的一定要測**：`/unit-test` 的任務單漏掉受測類別的任何一個確認過的情境，就不能派工。類別改名或搬家後，要同步修改情境最後一行的程式位置，否則不會檢查。

靠 AI 判斷、程式無法保證的部分：有沒有找出所有漏洞、題目值不值得問，以及「程式現在的結果」說得對不對。

## 改掉規則時，留下原因

負責專案的人會一直換，所以規則和「為什麼改」要跟著程式留在專案裡。`/unit-test` 寫的每個測試就是一條規則：標題寫規則，測試證明程式真的這樣做。之後每個改動 PR，CI 會拿**改動前的測試**跑**改動後的程式**，失敗的就是被改掉的規則，例如：

```text
不通過　`example.HoldPolicyTest#rejectsAtLimit`
  原本：UT-007 已預約 5 本時拒絕
  現在：UT-007 已預約 5 本時拒絕
  程式的行為變了，但測試標題還是舊的規則
  沒有留下修改原因
```

不是故意改的就把程式改回來；是故意的，就更新測試與標題並提交，再於開 PR 前執行（Claude 改完程式後也可以自己執行）：

```text
/unit-test-why
```

AI 會從提交訊息和程式差異起草原因，看不出來就直說。工程師用表單選「原因正確」、「我自己寫」或「這不是故意改的」，確認後才存成 [OpenSpec](https://github.com/Fission-AI/OpenSpec) 的變更紀錄：`openspec/changes/archive/<日期>-<名稱>/proposal.md`。OpenSpec 自己只檢查格式，不會執行程式，也不會擋下沒寫原因的紀錄，所以核對由 `.opencode/tools/check_rule_changes.py` 負責。

由程式強制的部分：

- 規則變了，測試標題沒更新，或這次改動沒有新增寫了原因的紀錄，就不通過。舊紀錄不能抵用。
- 刪掉規則的測試也要寫原因；只是改方法名稱或搬到別的檔案不用。
- 舊測試無法和新程式一起編譯時，工具分不出規則有沒有變，要為那個測試類別寫一次原因。

擋不住的部分：

- 原因寫得敷衍或寫錯，例如只寫「需求變更」，要靠審 PR 的人把關。
- 沒有測試的規則被改掉，不會發現。只看標題或註解有 `UT-001` 這種編號的測試，所以重要的功能要先用 `/unit-test` 補起來。
- 測試通過只代表程式現在這樣做，不代表當初就該這樣做。
- 紀錄是一般檔案，AI 或人都可以不經過表單直接新增，CI 看不出差別。

## 在 CI 強制把關

本機驗證可能被跳過，所以 PR 上要再驗一次。同一份範本包含兩項檢查：一般 PR 執行上一節的規則變更把關，AI 測試的 PR 重新驗證測試。CI 對 `opencode/unit-test/` 開頭的分支重跑和本機相同的驗證：固定規則、測試、覆蓋率與突變測試。PR 如果改了 `XTest.java` 以外的檔案，直接不通過。確認過的改法由發布工具寫在該類別的 commit 訊息，CI 逐項比對：有紀錄的列為提醒，沒有紀錄的不通過；CI 只比對紀錄，不判斷理由。CI 不需要密鑰，也不呼叫模型；檢查工具取自目標分支，PR 改不到。

先把 `.opencode/tools` 提交到目標分支，再依平台套用範本。工具不會自動修改專案的 CI 設定。

| 平台 | 範本 | 擋住合併的設定 |
| --- | --- | --- |
| GitHub | `.opencode/ci/github.yml` 複製到 `.github/workflows/unit-test-check.yml` | Settings → Rulesets → 對預設分支加入必過檢查「AI 測試把關」與「規則變更把關」 |
| GitLab | `.opencode/ci/gitlab-ci.yml` 的工作加進 `.gitlab-ci.yml` | Settings → Merge requests → Merge checks → Pipelines must succeed |
| Azure DevOps Services | 用 `.opencode/ci/azure-pipelines.yml` 建立 pipeline | 目標分支的 Branch policies → Build validation → 設為 Required |

- 沒有開啟右欄的設定時，紅燈只會顯示，擋不住合併。
- GitHub 與 GitLab 範本要把 Java 版本改成專案宣告的版本。
- Azure Repos 的草稿 PR 不會自動觸發 pipeline，要等 PR 改為正式，或手動執行。
- 需要帳密的私有套件庫，要由專案自行在 CI 設定 Maven 的 `settings.xml`。測試程式讀得到 CI 裡的檔案，請使用唯讀帳號。
- 可列舉的組合沒測完時，CI 只提醒、不擋。AI 說明過「測不到」的組合只記在本機，CI 分不出來；本機驗證仍會擋。
- 只看分支名稱決定要不要檢查。把 AI 寫的測試改放到其他名稱的分支，CI 不會重新驗證測試品質。

## 以 Claude Code 更新 Javadoc

前置條件和啟用方式同「以 Claude Code 建立單元測試」，第一次使用時另外要同意啟用 `javadoc` 工具：

```text
/javadoc                                             整個專案
/javadoc src/main/java/com/example/OrderService.java 只處理這個檔案
```

1. 從遠端預設分支建立獨立的 Git worktree，不會動到目前的工作目錄。
2. 協調代理分批派工，每個檔案一個 `javadoc-worker` 子代理。下一批有哪些檔案由工具決定；派出兩次都沒有回報的檔案列為未完成。
3. 子代理回報完成時，工具當場檢查公開宣告有沒有漏寫 Javadoc，漏掉就退回補完。
4. 全部檔案都有結果後才能驗證：還原未完成的檔案，確認只改了 Javadoc，再執行 Maven 編譯；專案有設定 `maven-javadoc-plugin` 時也會執行 Javadoc 檢查。
5. 建立一個 Draft PR，列出未完成的檔案，以及規格與原始碼衝突的宣告。

工具檢查不出內容寫得對不對，仍要人看。Maven 驗證沒通過時，整次都不會開 PR。

子代理只能讀取這次的 worktree，也只能透過工具改 Javadoc，由 `.claude/hooks/javadoc_guard.py` 強制限制。要換模型，直接改 `.claude/agents/javadoc-orchestrator.md` 與 `.claude/agents/javadoc-worker.md` 開頭的 `model`；目前協調代理沿用主對話的模型，子代理用 Haiku。

## 支援的 Java 版本

單元測試與 Javadoc 流程都支援 Java 8、11、17、21、25 的專案（目前的 LTS 版本）：

- 由 Maven 展開 `pom.xml`（含 parent 與 profile）後，讀取專案宣告的 Java 版本，再使用本機相同版本的 JDK 編譯、測試與做突變測試。
- 會依序尋找 `JAVA_HOME`、`PATH`、`JAVA_HOME_<版本>_*` 環境變數，以及 Linux、macOS、Homebrew、SDKMAN 與 IntelliJ 的常見安裝位置。
- 找不到相同版本時就停止，並說明專案需要哪一版、本機有哪些版本；不會改用其他版本，也不會自動安裝 JDK。兩個流程都在代理開始寫之前檢查。
- 專案沒有宣告 Java 版本時，使用目前的 JDK。
- 專案的 JaCoCo 太舊、無法分析所用的 JDK，或 Surefire 低於 2.22.2 時，只在驗證用的暫存 POM 換成最低可用版本，不會修改專案的 `pom.xml`；完整驗證結果的 `validation.java.plugin_upgrades` 會列出更換前後的版本。

有些專案宣告的版本和建置用的 JDK 不同，例如產出給 Java 8 使用、但以 JDK 17 建置。這時在該專案指定 JDK 路徑：

```bash
git config opencode.javaHome /path/to/jdk-17
```

指定後一律使用這個 JDK，版本和專案宣告的不同時會在結果註明。

這個設定只存在本機的 `.git/config`，不會被提交。Lombok、Mockito 等套件是否支援所用的 JDK，仍由專案自己的版本決定。Javadoc 流程（`/javadoc`）以同樣方式選 JDK，用來執行 Maven 編譯與 Javadoc 檢查。多模組專案以根目錄 `pom.xml` 宣告的版本為準。

目前使用的語法解析器（tree-sitter-java 0.23.5，尚無更新版）不認得 Java 25 的兩種新語法：`super()` 或 `this()` 之前先寫其他敘述，以及 `import module`。Javadoc 流程遇到這種檔案會列為未完成並保留原樣，不影響其他檔案。

## 支援的 Git 平台

單元測試與 Javadoc 的發布工具都依 remote 主機名稱自動選擇平台，並使用該平台的官方 CLI。執行前需自行安裝並登入：

| 平台 | CLI | 草稿形式 |
| --- | --- | --- |
| GitHub | `gh` | Draft PR |
| GitLab（含自架） | `glab`；自架需先 `glab auth login --hostname <主機>` | Draft MR |
| Azure DevOps Services（雲端） | `az` 加上 `az extension add --name azure-devops` | Draft PR |

主機名稱看不出平台時（例如自架 GitLab 使用 `git.example.com`），在該專案執行一次：

```bash
git config opencode.platform gitlab   # 或 github、azure-devops
```

這個設定只存在本機的 `.git/config`，不會被提交。Azure DevOps 官方 CLI 不支援自架的 Azure DevOps Server，因此這裡也不支援。

## 修改這些工具時

每個 PR 都會執行下列檢查，本機可用同樣的指令先跑：

```bash
uv run ruff check    # lint：設定在 pyproject.toml
uv run mypy          # 嚴格型別檢查
uv run pytest -n auto --dist worksteal .opencode/tests
```

- 工具之間交換的紀錄，格式都定義在 `.opencode/tools/unit_test_records.py`。欄位改名或刪除時，mypy 會指出還在使用舊欄位的地方。
- 型別和 lint 看不到的約定由 `.opencode/tests/test_repository.py` 檢查，例如每種驗證狀態都要寫進提示詞、CI 與工具檔頭的套件版本要一致。
- CI 設定 `FORBID_SKIPS=1`，少裝套件而略過測試時會失敗。本機沒有這項限制。
- 新增 CI 工作時，要列進 `.github/workflows/tests.yml` 的「全部檢查通過」。
