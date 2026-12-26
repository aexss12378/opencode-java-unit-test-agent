---
description: 更新整個 Maven 專案或指定單一 Java 檔案的 Javadoc，驗證後建立 Draft PR
argument-hint: "[單一 Java 檔案路徑]"
disable-model-invocation: true
context: fork
agent: javadoc-orchestrator
---

請依 `/javadoc` 的固定流程完成所有派工並回報結果。

工程師指定的範圍（空白代表整個 Maven 專案，否則是一個 Java 檔案路徑）：$ARGUMENTS
