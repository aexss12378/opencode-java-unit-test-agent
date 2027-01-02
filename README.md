# 用 Claude Code 替 Java 專案補單元測試和 Javadoc

給 Maven 專案使用的 Claude Code 指令：

- `/unit-test`：AI 先看懂專案、決定要測什麼，再寫單元測試。
- `/unit-test-prune`：刪掉多餘的舊測試，確認沒有少抓錯誤。
- `/unit-test-spec`：規格沒寫清楚時，AI 出選擇題請你決定。
- `/unit-test-why`：改掉規則時，留下原因給下一個接手的人。
- `/javadoc`：AI 補齊或修正公開 API 的 Javadoc。

`/unit-test`、`/unit-test-prune` 和 `/javadoc` 都會開 Draft PR，不會改你正在編輯的檔案，也不會自動合併。

AI 說「寫好了」不算數，要通過程式檢查才會開 PR。`/unit-test` 會故意把受測程式改壞，看測試抓不抓得到，避免只有涵蓋率、抓不到錯的測試。

## 安裝

需要：

- [Claude Code](https://code.claude.com/docs)、`python3` 和 [`uv`](https://docs.astral.sh/uv/)
- 專案宣告的那一版 JDK，支援 Java 8、11、17、21、25
- Git 平台的指令工具，先登入：GitHub 用 `gh`，GitLab 用 `glab`，Azure DevOps 雲端版用 `az`

這個儲存庫已經裝好，可以直接試。要用在自己的專案：

1. 確認是 Maven 專案，`pom.xml` 可以在子資料夾。專案沒有 `mvnw` 時，電腦要先裝好 `mvn`。
2. 把 `.claude/`、`.opencode/` 和 `.mcp.json` 複製到專案根目錄。專案原本就有 `.claude/settings.json` 或 `.mcp.json` 時，要合併內容，不要覆蓋。
3. 在 `.gitignore` 加上 `unit-test-worktrees/` 和 `javadoc-worktrees/`。
4. 提交並推送到遠端。

## 使用

先切到要合併回去的分支（通常是 `main`），更新到最新，而且沒有未提交的修改。在專案根目錄執行 `claude`，第一次會詢問是否信任專案、是否啟用 `unit-test` 和 `javadoc` 工具，都要同意。

### 補單元測試

```text
/unit-test                               整個專案，重要的先做
/unit-test OrderPlacementService         只做這個類別
/unit-test com.example.order 做 10 個    只做這個套件，最多 10 個
/unit-test 只做 v1.2 之後改過的類別      v1.2 可換成任何 Git 標籤、提交或分支
```

在 claude.ai 的專案討論串裡不能用 `/unit-test`，直接請 Claude「替 OrderPlacementService 補單元測試」就會走同樣的流程，不用另開對話。

中途停止沒關係，再執行一次 `/unit-test` 會接著做。每個類別的進度，以及不測的理由，都在這份清單：

```bash
cat "$(git rev-parse --git-common-dir)/opencode-unit-test-plan.md"
```

同一個功能的測試會放在同一個 PR。審查時先看 PR 最上方「要工程師決定的事」，例如規格互相矛盾。

專案有規格時，放在根目錄的 `README`、`docs/` 或 `openspec/specs/`，AI 會依規格寫測試。要用 Markdown 這類純文字檔，PDF、Word 和 Excel 讀不到。**沒有規格時，測試只記錄程式現在怎麼做，不代表這樣做是對的。**

### 刪掉多餘的舊測試

```text
/unit-test-prune com.example.order.OrderPlacementService
```

只有另一個測試用過同樣的輸入、也抓得到同樣的錯誤時才會刪。刪完會重跑，少抓任何一個錯誤就放回去，再開 Draft PR。PR 會列出刪了哪些、由哪個測試取代和理由。判斷方式和限制見[工具說明](.opencode/README.md#刪掉多餘的舊測試)。

### 規格沒寫清楚時，先回答問題

```text
/unit-test-spec OrderPlacementService    也可以指定功能；不填就是整個專案
```

AI 找出規格沒寫清楚的地方，一次問一題選擇題，例如「總額剛好等於上限，可以通過嗎？」。你的回答會寫進 `openspec/specs/`，提交後再執行 `/unit-test`，就會照著測。不確定可以跳過，按 `Esc` 隨時停止。

### 改掉規則時，留下原因

`/unit-test` 寫的每個測試就是一條規則。之後改程式改掉了某條規則，卻沒寫原因，CI 就不通過，這樣換人接手也查得到為什麼改。改好程式和測試並提交後，開 PR 前執行：

```text
/unit-test-why
```

AI 起草原因，你確認或自己寫，再把產生的檔案一起提交。要先[設定 CI](.opencode/README.md#在-ci-強制把關)，才會擋下沒寫原因的 PR。

### AI 寫新功能時，標明哪些是自己猜的

規格沒講、由 AI 自己決定的事，要在程式上方標明，不然 CI 不通過：

```java
// 推測：規格沒寫逾期幾本算太多，先用 3 本
if (overdue >= 3) {
```

之後執行 `/unit-test-spec`，AI 會把這些推測一題一題問你。你只要回答對或不對，工具會寫進規格、拿掉標記，並記下是哪個帳號回答的。做法和限制見[工具說明](.opencode/README.md#新決定要有依據)。

### 補 Javadoc

```text
/javadoc                                             整個專案
/javadoc src/main/java/com/example/OrderService.java 只處理這個檔案
```

這個指令從遠端的預設分支開始做，還沒推送的修改不會算進去。

## 限制

- **合併前一定要有人看。** 程式能檢查測試有沒有執行、抓不抓得到錯，無法判斷預期結果或 Javadoc 內容對不對。
- **沒有測試的規則被改掉，不會發現。** 原因寫得敷衍也擋不住，要靠審 PR 的人。
- **不是沙箱。** AI 寫的測試會用你的帳號執行，讀得到你的檔案，也能連網路。需要隔離時，請在沒有帳密的容器裡執行。
- 只支援 Maven 和 Claude Code；Gradle 和 Ant 專案會直接停下。多模組專案可以用，但原始碼要在各模組的 `src/main/java`。
- 專案要先能用 Maven 編譯，而且已經加入 JUnit。工具會在寫測試前試跑一次，跑不起來就說明原因並停下。
- 測試框架支援 JUnit 4 和 JUnit 5 以上，不支援 TestNG 和 Spock。
- 只寫單元測試。資料庫查詢這類要接外部系統才測得到的程式，需要另外寫整合測試。
- 不支援自架的 Azure DevOps Server。

## 更多說明

[工具說明](.opencode/README.md)：更換模型、調整設定、在 CI 擋下不合格的測試、檢查規則，以及如何修改這些工具。

## 附帶的範例專案

`src/` 是用來試跑工具的 Spring Boot 訂單平台，包含報價、結帳、訂單放行和訂單狀態。使用 Java 17，用 `./mvnw spring-boot:run` 啟動，預設網址是 `http://localhost:8080`。

規格如下，和程式衝突時以規格為準：

- `docs/pricing-rules.md`：折扣計算與取位
- `docs/order-placement-rules.md`：訂單放行、風險、庫存、付款與補償
- `docs/order-lifecycle-rules.md`：訂單狀態轉移與付款期限
- 公開 API 的 Javadoc：類別或方法特有的行為
- Bean Validation 註記與 `src/main/resources/application.yml`：輸入限制與設定值
