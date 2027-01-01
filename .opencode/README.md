# 工具說明

安裝和基本用法看[專案首頁](../README.md)。這份給要調整設定、設定 CI 或修改工具的人。

- [設定](#設定)
- [單元測試流程](#單元測試流程)
- [單元測試的檢查](#單元測試的檢查)
- [沒有規格時找可疑處](#沒有規格時找可疑處)
- [請工程師決定規格](#請工程師決定規格)
- [規則變更把關](#規則變更把關)
- [在 CI 強制把關](#在-ci-強制把關)
- [Javadoc 流程](#javadoc-流程)
- [Java 版本](#java-版本)
- [Git 平台](#git-平台)
- [查看紀錄](#查看紀錄)
- [修改這些工具時](#修改這些工具時)

## 設定

模型寫在 `.claude/agents/` 各檔案開頭的 `model`，可填 `inherit`（沿用主對話的模型）、`opus`、`sonnet`、`haiku`、`fable` 或完整模型名稱：

| 檔案 | 工作 | 目前設定 |
| --- | --- | --- |
| `.claude/agents/unit-test.md` | 寫一個類別的測試 | `haiku` |
| `.claude/agents/unit-test-spec.md` | 找出規格漏洞並提問 | `inherit` |
| `.claude/agents/unit-test-why.md` | 起草規則為什麼改 | `inherit` |
| `.claude/agents/javadoc-worker.md` | 寫一個檔案的 Javadoc | `haiku` |

`/unit-test` 由主對話決定要測什麼、列出規則、查證理由，用的是主對話目前的模型，執行前用 `/model` 切換。`/javadoc` 的派工也由主對話負責。

下列環境變數要在開啟 Claude Code 前設定：

| 環境變數 | 用途 | 預設 |
| --- | --- | --- |
| `UNIT_TEST_MAX_ATTEMPTS` | 每個類別最多驗證幾次 | `10` |
| `UNIT_TEST_MAX_CLASSES_PER_PR` | 一個 PR 最多幾個類別 | `10` |
| `UNIT_TEST_ENV_PASSTHROUGH` | 額外傳給測試的環境變數，用逗號分隔；測試程式讀得到內容 | 無 |
| `UNIT_TEST_BRIEF` | 設為 `off` 時，子代理只拿到規格檔位置，拿不到規則清單 | 開啟 |
| `UNIT_TEST_CONTEXT` | 設為 `full` 時，相依類別也給完整原始碼 | `compact` |
| `UNIT_TEST_FEEDBACK` | 設為 `full` 時，錯誤訊息不精簡 | 精簡 |

最後三項用來比較各種做法的效果，平常不用改。

## 單元測試流程

1. **盤點**：程式掃描 `src/main/java`，每個類別只留一行摘要和參考分數，不呼叫模型。純介面、只有資料的類別、設定類別與 Spring Data repository 會先排除。
2. **決定**：協調代理（執行 `/unit-test` 的主對話）決定哪些要測、先後順序，以及哪些不測和理由。漏掉任何一個候選，工具就不接受。
3. **列規則**：每個類別一張任務單，列出要測的規則和出處。工具會核對出處存在，並替規則編號。
4. **寫測試**：一批最多 10 個類別，每個類別由一個子代理在獨立的 Git worktree 處理。子代理只能修改 `unit-test-worktrees/*/src/test/**`，也不能執行 shell，由 `.claude/hooks/unit_test_guard.py` 強制限制。只派這一層，子代理不能再派子代理。
5. **發布**：依功能分組，整組重跑一次測試再開 Draft PR。沒通過的類別不會收進 PR，但會列出原因。PR 的目標是執行指令時所在分支的 upstream；沒有 upstream 時（例如雲端對話），改用和目前提交相同的遠端分支，預設分支優先。無法決定時，派工前就會停止。

協調用的工具只有主對話能呼叫，任何代理都不能用編輯工具改 `.git` 裡的驗證與確認紀錄。主對話執行 `/unit-test` 時不能使用 shell，其他權限和平常一樣；它若自己改了測試檔，內容就和驗證紀錄不符，提交與發布工具會拒絕。

- **照程式推測的測試會加註解**：規格沒寫、預期結果照當時程式的測試，發布工具會在方法上方加一行 `// 推測：…`，說明失敗代表行為變了，要再判斷是改壞還是刻意修改。同時測到規格和推測行為的，註解也會寫明；只依規格的不加。測試把[可疑的結果](#沒有規格時找可疑處)當成正確時，註解會改成說明那段程式可能有錯。專案不是用 UTF-8 編譯時，註解改用英文 `// Inferred: …`。之後補了規格，註解要等重做那個類別的測試才會更新。
- 盤點時會和遠端比對。目前的程式少了遠端分支上的提交就停止，避免測到舊版；連不到遠端時照常執行，並在結果註明沒有核對。
- 已有同名測試，或測試還在未合併分支的類別，預設不重做。直接指定類別，或指定只做改過的類別時不受此限。
- 同一個類別派出兩次都沒有回報，就列為停止。原始碼改過後會重新判斷。
- 工作樹會保留，供工程師檢查。

### 在 claude.ai 的專案討論串執行

專案討論串不會載入 `.mcp.json` 和 hook，所以另有 `.claude/commands/unit-test-project.md`。直接請 Claude 替某個類別補單元測試即可，不用另開對話。

- 協調代理用 `.opencode/tools/unit_test_cli.py` 執行同一套工具，檢查內容和 `/unit-test` 相同。
- 子代理仍然不能執行指令。它把驗證或提交的請求寫成檔案，由協調代理代為執行，所以不能自己宣布通過。
- **差別是沒有 hook 擋下寫入。** 改由每一輪檢查主專案有沒有多出變更，驗證時也會檢查工作樹。`.git` 裡的紀錄沒有額外保護，擋不住刻意竄改。
- 在雲端執行，而且沒有自己的 `~/.m2/settings.xml` 時，會改從 Google 的 Maven Central 鏡像下載，因為 Maven Central 常對雲端共用的 IP 限流。

## 單元測試的檢查

通過下列檢查，測試才會存成 commit。

### 專案跑得起來

派工前，每個模組先試跑一次：編譯正式程式，再執行一個空白測試，確認拿得到測試結果和覆蓋率。跑不起來就停止並說明原因，例如編譯失敗、沒有 JUnit、使用 TestNG。同一個提交只試跑一次。

不用調整專案，工具會自己處理：

- **多模組**：找出受測類別所在的模組，從最上層連同相依的模組一起編譯，只執行候選測試。多個模組有同名類別時不處理。
- **`pom.xml` 不在根目錄**，或沒有 `mvnw`：改用本機的 `mvn`。
- **設定成略過測試、忽略測試失敗，或寫死 `argLine`**：只在驗證時改掉。
- **原始碼不是 UTF-8**，例如 Big5：依 `pom.xml` 宣告的編碼讀取。測試檔裡的中文要寫成 `\uXXXX`，否則編譯後會變亂碼，工具會擋下。

`pom.xml` 的調整只存在驗證期間：單一模組寫在暫存檔；多模組直接改工作樹裡的檔案，跑完立刻還原。

### 測試與涵蓋率

測試要全部通過，行覆蓋率至少 80%。不能跳過測試（例如 `@Disabled`），也不能刪掉先前驗證過的案例。

### 規格都有讀到

這項在派工前檢查：

- 根目錄和各模組的 `README*`、`docs/` 與 `openspec/specs/` 的全部文字檔（Markdown、AsciiDoc、reStructuredText、`.txt`、`.feature`）都要交給協調代理。沒有讀完，或讀完後規格又改過，就不能派工。
- 每份規格都要有規則引用，或逐份說明為什麼用不到。說用不到、內文卻提到受測類別名稱的，會列在 PR 最上方請工程師確認。
- PDF、Word、Excel、PowerPoint 與 HTML 讀不出文字，會列在 PR 的「沒有測到的部分」。
- 同一份檔案裡漏掉其中一條規則、圖片裡的規則，以及 `src/main/resources` 的規格檢查不到。

### 規則都有測到

- 任務單的每條規則都要有實際執行過的測試，漏掉時會列出編號。
- 測試傳給受測方法的 `enum` 與 `boolean`，要涵蓋全部組合。超過 200 組的組合核對不到。
- 測試傳入的物件和受測物件自己，每種 `enum`、`boolean` 狀態都要出現過，例如一般書和限閱書各測一次。會看欄位、`isXxx()` 與 `hasXxx()`，最多往內三層；不要求狀態之間的交叉組合。
- 只列受測類別連同它呼叫的程式讀得到的狀態。同一個類別的其他方法會讀、這個方法沒讀的也要測，因為誤加條件時最容易用到，例如取消預約不該看讀者類型；整個類別都不讀的不列，例如療程類別不必測病人是否已過世。setter 這種只有一個動作的方法，只看自己讀的。是否讀得到由類別檔判斷，分不清楚會執行哪個實作時照樣列出；只透過反射，或由第三方套件讀取的狀態看不出來，不會列出。
- 每種狀態也要和方法出現過的每種結果一起出現過。例如限閱書只在被拒絕的案例用過，就要補一個借成功的案例。真的不可能時，補一組只差這個狀態的對照即可。結果只分種類：`true`／`false`、enum 值、空或有值的 `Optional`、回傳的類別（例如 `Left`／`Right`）、`null`、拋出例外；不看回傳物件的內容。
- 沒測的組合和物件狀態逐行列出，各有編號。AI 說明某一行測不到時，只放行那一行，並列在 PR。只差一個參數的組合會合併成一行，減少要寫的說明。
- 方法的寫法無法加上記錄結果的程式時（例如 `byte` 方法直接回傳常數），只略過那個方法的結果核對，並在 PR 的「沒有測到的部分」寫明類別、方法和原因。
- 物件狀態不核對這幾種方法：只回傳欄位、直接轉給自己另一個方法，或把一個欄位交給靜態方法換成同型別內容（結果不是 enum 或 boolean）的 getter、`equals`（包含它呼叫的逐欄比對方法）、`hashCode` 與 `toString`。它們沒有依狀態決定結果的規則，逐一要求只會列出不可能的組合。
- 物件狀態核對不到：替身、集合與 `Optional` 裡的物件、測試從沒傳入的物件、`private` 方法，以及只有一個運算式的 lambda。讀取狀態會影響測試時，改列在 PR 的「沒有測到的部分」。
- 這項核對只證明測試用過這種物件，不證明斷言正確。
- 規則有誤或做不到時，必須附理由，並列在 PR 最上方。測試失敗後改過的預期結果也列在同一處。

### 突變測試

工具逐一改壞受測類別的一小段程式，例如把 `<` 改成 `<=`，再執行測試。測試應該要失敗；沒有失敗，就代表抓不到這種錯。正式原始碼不會被改動。

改壞與執行由 [PIT](https://pitest.org/) 負責，選用規則全部打開。PIT 沒有「改變取位方式」和「傳錯參數」，由 `.opencode/tools/pit/` 的外掛補上。PIT 由受測專案的 Maven 下載，不會加進專案的 `pom.xml`；Java 8 專案使用 1.17.4，其他使用 1.30.1。同一行、同一類的改法合併成一項。

PIT 預設會略過靜態初始化，連寫成靜態常數的 lambda 規則也一起略過，所以這項功能已關閉。靜態初始化只在類別第一次使用時執行，PIT 會誤報沒抓到；這些改法會各開一個新的 JVM，再用全部測試確認一次。

有三種改法不列入，因為沒有測試該失敗：`hashCode` 裡的改法（少算一個欄位仍符合 Java 的規定），以及把 `return NONE;` 改成回傳 `null`，而 `NONE` 本來就是值為 `null` 的常數。第三種是 enum 的 `switch`：編譯器會產生一張對照表，改了這張表、但從類別檔能確認每個 `switch` 的走向都沒變時才略過；無法確認的照樣列出。

找不到任何可改壞的程式，或 PIT 漏掉有判斷式的方法（以 JaCoCo 報告核對）時，驗證不會通過。

沒抓到的改法要補測試。補不了時，只接受兩種理由：

- `no-effect`：改了對外行為也沒差。
- `spec-conflict`：規格互相矛盾，或和程式衝突，不知道哪個才對。

理由由子代理提出，再由協調代理逐項查證，不成立就退回。還有任何一項沒判斷，整批都不發布。理由和位置會列在 PR，對不對仍要人看。

受測類別可以使用 Lombok，自動產生的程式碼不列入。其他工具產生的程式碼要帶有名稱是 `Generated` 的註解，PIT 才會略過。

### 測試寫法

執行測試前，先用 [PMD](https://pmd.github.io/) 檢查 AI 寫的那支測試檔，不檢查專案原有的程式。`@SuppressWarnings` 和 `// NOPMD` 不能關掉檢查。

| 規則 | 擋下的寫法 |
| --- | --- |
| `ThreadSleep` | 等待真實時間 |
| `CurrentTime`、`RandomValue` | 讀取目前時間、使用沒有固定種子的隨機值 |
| `ExternalResource` | 碰檔案、網路、資料庫或外部程式 |
| `SpringContext` | 啟動 Spring 或 Testcontainers |
| `TestOrder` | 指定測試執行順序 |
| `MissingAssertion` | 沒有斷言、斷言永遠成立，或只檢查非 null；斷言寫在同一支檔案的輔助方法也算數 |
| `SwallowedAssertion` | 用 catch 吃掉斷言錯誤 |
| `SwallowedException` | 用 catch 吃掉例外，沒丟出例外也通過 |
| `ConditionalAssertion` | 斷言放在 `if` 或 `ifPresent` 裡，可能沒執行 |
| `BroadException` | 只預期 `Exception` 或 `RuntimeException` |
| `NeverWithConcreteArguments` | `verify(..., never())` 只檢查某一組參數 |
| `VerifiedQuery` | 已設定回傳值的查詢，又用 `verify` 檢查有沒有呼叫 |
| `MockedTarget`、`MockedValue` | 把受測類別，或字串、數字、時間、集合換成替身 |
| `InjectMocks` | 使用 `@InjectMocks` |

受測類別本身就讀取目前時間、使用隨機值、等待、碰外部資源、丟出廣泛的例外，或以欄位注入相依物件時，對應的規則會自動放寬。規則和理由都寫在 `.opencode/tools/lint/ruleset.xml`。

### 執行環境

- 測試只拿得到 Maven 與 JVM 需要的環境變數，拿不到 `GH_TOKEN` 這類憑證。但這不是沙箱：測試仍讀得到 `~/.m2/settings.xml`、`gh` 的登入檔和 proxy 網址裡的密碼。
- 驗證時的調整只寫在用完就刪的暫存 pom，不會修改專案的 `pom.xml`。專案沒有啟用 JaCoCo 時會自動補上；有 Groovy 測試（GMavenPlus）時略過不編譯。

## 沒有規格時找可疑處

舊程式沒有規格，就沒有標準答案，工具不能認定程式是錯的。測試仍照現況寫，但會把可疑的地方附上證據，列在 PR 最上方給該專案的工程師判斷。不會擋下測試，也不會告訴寫測試的子代理。依證據的可信度分三種：

| 來源 | 找什麼 | 誰核對 |
| --- | --- | --- |
| 測試實際跑到的例外 | 沒有人寫 `throw`、卻從受測類別漏出來的例外，例如對 `null` 呼叫方法、除不盡、清單是空的 | 工具執行時記錄，確定會發生 |
| [SpotBugs](https://spotbugs.github.io/) | 忽略 `BigDecimal.add` 的結果、整數除法後才轉成小數、用 `==` 比較 `Long`、檢查 `null` 前就先使用等 | 工具掃描，可能誤報 |
| 協調代理讀程式 | 同一條規則兩處算法不同；程式和註解、名稱或訊息矛盾 | 工具只核對引用的原文存在並查出行號；是否真的矛盾、舉的例子對不對，由 AI 判斷 |

- 例外只限測試實際跑到的。規格要求丟出的、程式用 `throw` 或 `Objects.requireNonNull` 刻意檢查的、受測類別自己處理掉的，以及測試叫替身丟出的都不列。讀不到原始碼而無法確認時也不列。建構子、getter 與 `equals` 這類沒有加上記錄程式的方法看不到。
- SpotBugs 只掃受測類別，只在提交時執行一次。規則在 `.opencode/tools/spotbugs/filter.xml`，只留可能算錯的寫法，不含命名、封裝、效能建議。2027-01-01 掃過三個公開套件（commons-lang 2.6、killbill-invoice 0.25.4、broadleaf-framework 3.1.15）共 1,029 個類別，篩選後回報 18 處。由受測專案的 Maven 下載，不會加進專案的 `pom.xml`；Java 8 使用 4.8.6，其他使用 4.10.5。無法執行時不擋測試，原因列在 PR 的「沒有測到的部分」。
- 協調代理每條規則都要回答有沒有矛盾。引用的原文不在檔案裡、出現不只一次、兩段重疊，或都和受測類別無關，就不能派工。它沒發現的矛盾，工具也不會知道。

## 請工程師決定規格

`/unit-test-spec` 把回答寫成 [OpenSpec](https://github.com/Fission-AI/OpenSpec) 格式的情境，存在 `openspec/specs/<功能>/spec.md`，不需要安裝 OpenSpec。和其他規格不同時，以工程師確認過的為準。

由程式強制的部分：

- **AI 不能代答**：答案由 Claude Code 的表單直接交給工具，寫進規格的文字也由工具組成。這個代理沒有修改檔案的權限。唯一例外是你自己設定了會自動回答表單的 `Elicitation` hook。
- **沒回答就不寫**：選「不確定」或中途停止，規格都不會改。
- **不同答案要有不同結果**：選項都一樣的題目會被退回；同一個情境也不會再問一次。
- **確認過的一定要測**：任務單漏掉受測類別的任何一個確認過的情境，就不能派工。類別改名或搬家後，要同步修改情境最後一行的程式位置，否則不會檢查。

靠 AI 判斷、程式無法保證的部分：有沒有找出所有漏洞、題目值不值得問，以及「程式現在的結果」說得對不對。

## 規則變更把關

有 `UT-001` 這種編號的測試就是一條規則：標題寫規則，測試證明程式真的這樣做。CI 拿**改動前的測試**跑**改動後的程式**，失敗的就是被改掉的規則，例如：

```text
不通過　`example.HoldPolicyTest#rejectsAtLimit`
  原本：UT-007 已預約 5 本時拒絕
  現在：UT-007 已預約 5 本時拒絕
  程式的行為變了，但測試標題還是舊的規則
  沒有留下修改原因
```

`/unit-test-why` 從提交訊息和程式差異起草原因，工程師用表單確認後，存成 OpenSpec 的變更紀錄 `openspec/changes/archive/<日期>-<名稱>/proposal.md`。OpenSpec 自己只檢查格式，不會執行程式，也不會擋下沒寫原因的紀錄，所以核對由 `.opencode/tools/check_rule_changes.py` 負責。

由程式強制的部分：

- 規則變了，測試標題沒更新，或這次改動沒有新增寫了原因的紀錄，就不通過。舊紀錄不能抵用。
- 刪掉規則的測試也要寫原因；只是改方法名稱或搬到別的檔案不用。
- 舊測試無法和新程式一起編譯時，工具分不出規則有沒有變，要為那個測試類別寫一次原因。

擋不住的部分：

- 敷衍或寫錯的原因、沒有測試的規則，以及沒跟著更新的說明文件。
- 測試通過只代表程式現在這樣做，不代表當初就該這樣做。
- 紀錄是一般檔案，AI 或人都可以不經過表單直接新增，CI 看不出差別。

## 在 CI 強制把關

本機驗證可能被跳過，所以 PR 上要再驗一次。同一份範本包含兩項檢查：一般 PR 執行[規則變更把關](#規則變更把關)，AI 測試的 PR 重新驗證測試。CI 對 `opencode/unit-test/` 開頭的分支重跑和本機相同的驗證。PR 如果改了測試檔以外的檔案，直接不通過。本機確認過的突變測試理由寫在 commit 訊息，CI 只比對有沒有紀錄，不判斷理由。CI 不需要密鑰，也不呼叫模型；檢查工具取自目標分支，PR 改不到。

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
- 可列舉的組合或物件狀態沒測完時，CI 只提醒、不擋。AI 說明過「測不到」的組合只記在本機，CI 分不出來；本機驗證仍會擋。
- 只看分支名稱決定要不要檢查。把 AI 寫的測試改放到其他名稱的分支，CI 不會重新驗證測試品質。

## Javadoc 流程

1. 從遠端預設分支建立獨立的 Git worktree。
2. 每個檔案派一個子代理；太大的檔案分成幾份，見[大檔案](#大檔案)。派出兩次都沒有回報的檔案列為未完成。
3. 子代理回報完成時，工具當場用 [Checkstyle](https://checkstyle.org/) 檢查漏寫與格式，不合格就退回修正。
4. 還原未完成的檔案，確認只改了 Javadoc，再執行 Maven 編譯。專案有設定 `maven-javadoc-plugin` 時，也會執行 Javadoc 檢查。
5. 建立一個 Draft PR，列出未完成的檔案，以及規格與原始碼衝突的宣告。Maven 驗證沒通過時，整次都不會開 PR。

寫法照業界規範，沒有另外訂一套：哪些要寫、格式與標籤順序照 [Google Java Style 第 7 節](https://google.github.io/styleguide/javaguide.html#s7-javadoc)；Google 沒有規定的 `@param`、`@return`、`@throws` 是否必填，照 [Oracle 的 Javadoc 指南](https://www.oracle.com/technical-resources/articles/java/javadoc-tool.html)。

- 可以不寫的只有兩種：直接傳回欄位或直接存進欄位的 getter、setter，以及標了 `@Override` 的方法。由工具看程式內容判斷，`getTotal()` 這種有計算的方法不能略過。
- 私人或套件可見、原本沒有 Javadoc 的宣告不會新增，由寫入工具擋下。檔案開頭的授權聲明等不屬於任何宣告的註解不檢查。
- 檢查規則在 `.opencode/tools/javadoc/checkstyle.xml`，全部使用 Checkstyle 內建的檢查。Checkstyle 由專案自己的 Maven 下載（第一次約 20 MB），不會加進專案的 `pom.xml`。
- 工程師用 `/unit-test-spec` 確認過的規則，會以 Javadoc 標準寫法附在對應方法，例如 `@see "openspec/specs/loan/spec.md：逾期 2 筆，借書"`。由工具依規格記錄的程式位置產生，不靠 AI；規格改名或刪除後，下次執行 `/javadoc` 會跟著更新。規格只記方法名稱，所以同名的多載都會附上。只有測試、還沒確認成規格的規則不會附，因為測試沒有記錄對應哪個方法。
- 只支援 `/** */`，不支援 Java 23 起的 `///` Markdown 寫法。

派工由執行 `/javadoc` 的主對話負責，只有一層子代理；協調用的工具只有主對話能呼叫。子代理只能讀取這次的 worktree，也只能透過工具改 Javadoc，由 `.claude/hooks/javadoc_guard.py` 強制限制。

### 各種專案結構

- **多模組、`pom.xml` 不在根目錄、沒有 `mvnw`**：偵測方式和單元測試相同。一個儲存庫可以有好幾個獨立的 Maven 專案，驗證時只編譯有改到的模組與相依的模組。
- **派工前先編譯一次**：編譯不過、缺少 JDK，或使用 Gradle、Ant 的部分不派工，原因列在 PR 的未完成檔案；全部都不能處理時直接停止並說明原因。
- **原始碼不是 UTF-8**，例如 Big5：由工具轉好再交給子代理，寫回時維持原本的編碼。Javadoc 用到該編碼沒有的字會被退回；判斷不出編碼的檔案不處理。子代理為了查證而自己開的其他非 UTF-8 檔案，中文仍會是亂碼。

### 大檔案

一個子代理讀完上萬行時，對話會被自動壓縮，後面只能憑摘要寫。所以超過 50,000 個字元的檔案（中文字算兩個）由 `java_parts.py` 切開，每份交給一個子代理：

- **大小**：50,000 個字元是 Claude Code 單次工具結果的上限，一份剛好一次讀完，估計不超過 25,000 個 token。Haiku 5.5 要超過 100,000 個 token 才會漲價，約 367,000 個 token 才會自動壓縮，還有空間查證與修正。
- **怎麼分**：不照行數切。多載、互相呼叫、用到同一個欄位的方法優先放在一起，只有它們呼叫的私有方法也一起附上。每個宣告只由一份負責。
- **順序**：被呼叫的先寫，呼叫它的看得到寫好的說明；互相呼叫時先放行其中一份。型別的總說明最後寫。
- **寫回**：子代理只交文字，工具逐份檢查，全部有結果後才寫回檔案。有幾份沒完成時，那幾份的宣告保持原樣並列在 PR，其餘照常更新。
- **仍然被壓縮時**：`PreCompact` hook 會記下來，子代理要重新讀過原始碼，寫入工具才會放行。

2026-12-26 用 Haiku 5.5 比較過一次：拿 Hadoop 一個 8,021 行的檔案，去掉原有 Javadoc，整份讀和切開讀各寫一次，再由 Opus 5.6 在不知道做法的情況下評 36 個方法。切開讀較好的有 15 個，整份讀較好的有 2 個，其餘差不多；漏寫重要行為分別是 3 處和 18 處。只測一個檔案、各跑一次，不能推論到所有專案。

單一方法就超過上限時不會切開，由子代理用 `Read` 分段讀。關係只看同一個檔案，以名稱和參數數量比對；散在很多份的規則仍可能看漏。

## Java 版本

兩個流程都支援 Java 8、11、17、21、25：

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

這個設定只存在本機的 `.git/config`，不會被提交。Lombok、Mockito 等套件是否支援所用的 JDK，仍由專案自己的版本決定。Javadoc 流程（`/javadoc`）以同樣方式選 JDK，用來執行 Maven 編譯與 Javadoc 檢查。多模組專案，單元測試以受測類別所在模組宣告的版本為準，Javadoc 會一次編譯多個模組，所以用其中宣告的最高版本。

目前使用的語法解析器（tree-sitter-java 0.23.5，尚無更新版）不認得 Java 25 的兩種新語法：`super()` 或 `this()` 之前先寫其他敘述，以及 `import module`。Javadoc 流程遇到這種檔案會列為未完成並保留原樣，不影響其他檔案。

## Git 平台

發布工具依 remote 的主機名稱選擇平台，並使用該平台的官方指令工具：

| 平台 | CLI | 草稿形式 |
| --- | --- | --- |
| GitHub | `gh` | Draft PR |
| GitLab（含自架） | `glab`；自架需先 `glab auth login --hostname <主機>` | Draft MR |
| Azure DevOps Services（雲端） | `az` 加上 `az extension add --name azure-devops` | Draft PR |

Claude Code 雲端不開放 `gh pr` 使用的 GraphQL，遇到時自動改用 GitHub REST API 開 PR。

主機名稱看不出平台時（例如自架 GitLab 使用 `git.example.com`），在該專案執行一次：

```bash
git config opencode.platform gitlab   # 或 github、azure-devops
```

這個設定只存在本機的 `.git/config`，不會被提交。Azure DevOps 官方 CLI 不支援自架的 Azure DevOps Server，因此這裡也不支援。

## 查看紀錄

單元測試的紀錄存在各工作樹的 Git 目錄，移除工作樹時會一併刪除。先取得位置，`<名稱>` 換成 `unit-test-worktrees/` 底下的資料夾：

```bash
git -C unit-test-worktrees/<名稱> rev-parse --absolute-git-dir
```

| 檔案 | 內容 |
| --- | --- |
| `opencode-unit-test-validations.jsonl` | 每次驗證的狀態、耗時、覆蓋率與突變測試結果 |
| `opencode-unit-test-output/<序號>/` | 當時的測試檔、完整結果與 Surefire 報告；Maven 失敗時另有 `maven.log` |
| `opencode-unit-test-context.jsonl` | 子代理讀了哪些原始碼、省略了什麼 |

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
- 新增 CI 工作時，要列進 `.github/workflows/tests.yml` 的「全部檢查通過」。這個 repo 的規則變更把關也由它呼叫，沒通過就不能合併。
