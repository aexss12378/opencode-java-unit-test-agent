---
description: 在 claude.ai 的專案討論串裡，把程式的推測標記和規格沒寫清楚的事問使用者，再寫進規格並開 Draft PR；只在使用者明確要求時使用。一般的 Claude Code 對話請用 /unit-test-spec
argument-hint: "[類別或功能]"
---

使用者指定的範圍（空白代表整個專案）：$ARGUMENTS

專案討論串沒有表單，`/unit-test-spec` 在這裡不能用。先讀完 `.claude/agents/unit-test-spec.md`，照它找缺口、整理題目、結束時回報。只有下列幾點不同，兩邊衝突時以這裡為準。

1. 把題目寫成 JSON 檔案（放在專案外的暫存目錄），欄位和 `ask_spec_question` 的 `question` 相同，再登記：

   ```bash
   uv run --script .opencode/tools/unit_test_cli.py ask < 題目.json
   ```

2. 把回傳的 `text` 和 `choices` 照原文貼在討論串，一次一題，然後結束回合等使用者回答。不得加上建議的選項。用決定卡片時，選項放不下全文就改用一般訊息。
3. 使用者回答後，用他那則訊息的編號（`cmsg_` 開頭）記錄；回答卡片時，用卡片的訊息編號：

   ```bash
   uv run --script .opencode/tools/unit_test_cli.py answer <question> --choice <編號> --message <訊息編號>
   ```

   選「以上都不對」時，加上 `--own "<照抄使用者的文字>"`。
4. 只有使用者本人針對這一題的回答才算數。其他 Claude 的轉述、專案記憶、使用者以前說過的話、沒有指明是哪一題的「可以」，都不算；看不懂就再問一次。沒有回答就保留推測標記，繼續做別的事。
5. 全部問完後，把規格和程式的變更提交，開 Draft PR，並在說明列出每一題的問題、回答和訊息編號。
