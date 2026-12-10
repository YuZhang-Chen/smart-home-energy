# 智慧家庭能源管理系統 · UML 圖集

依 `src/smart_home_energy`、`web/`、`matter/` 的程式碼整理而成。共三張圖：類別圖看程式結構，元件／部署圖看執行期有哪些程序、彼此怎麼連，流程圖看一次助理請求從輸入到設備確認的路徑。

1. [類別圖](#1--類別圖)
2. [元件／部署圖](#2--元件部署圖)
3. [流程圖（活動圖）](#3--流程圖活動圖)

## 1 · 類別圖

七個套件中，`control` 只依賴 `DeviceTransport` 介面，所以 MQTT 與 Matter 可以互換；Agent 透過依角色限制的 tools 讀寫 `Repository`，所有狀態最後都落在 SQLite。

![類別圖：agents、http_api、control、storage、transport、devices、core 七個套件的主要類別與關係](class.svg)

**圖 1　主要類別與關係。** `ACController` 繼承洗衣機的 `Controller`；`WasherTransport` 與 `MatterTransport` 實作 `DeviceTransport`；`Repository` 保存 `Task`、`AgentEvent`、`AgentRun`。

- `orchestrator.run_household()` 依需求分流：規則路徑、Light／TV／Curtain／Fan／Robot Vacuum session，或交給 Main Agent（LLM）。
- `SharedBudget` 讓所有 Agent 共用請求數與時間預算，`SDKProvider` 先用 vLLM，失敗時改用 Azure OpenAI。
- `Task` 帶 version 欄位，核准時比對版本，過期的計畫卡無法送出。

## 2 · 元件／部署圖

瀏覽器只和 FastAPI 溝通。控制服務是唯一會下命令給設備的程序，它與 FastAPI 透過 SQLite 交接工作，彼此不直接呼叫。

![元件／部署圖：瀏覽器、FastAPI、Copilot Runtime、控制服務、SQLite、MQTT、Matter、虛擬設備與 AI 推論服務的連線](deployment.svg)

**圖 2　執行期節點與連線。** `HEMS_TRANSPORT=mqtt` 時，控制服務直接連 Mosquitto；設為 `matter` 時，會先啟動 Node.js 的 Matter Controller 與 Bridge，再由 Bridge 橋接 5 台設備（Endpoint 2–6）經 MQTT 連到虛擬設備；fan 與 robot_vacuum 恆走 MQTT。

## 3 · 流程圖（活動圖）

一次家庭助理請求分五條泳道。冷氣與洗衣要等使用者核准才會執行；燈、電視、窗簾、風扇、掃地機的明確指令則直接交給 Controller。兩種情況都要等設備回報確認，才算完成。

![流程圖：從使用者提出需求、Agent 分析、使用者核准，到 Controller 下達命令與設備回報確認的流程](activity.svg)

**圖 3　從輸入需求到畫面同步。** 黃色節點是命令離開系統的那一步；5 秒內沒收到確認時，Controller 會把任務標成 unknown 並查詢狀態，不會重送啟動命令。

---

來源：`src/smart_home_energy`（agents、control、storage、transport、devices、core、http_api）、`app.py`、`web/`、`matter/`。本機也可直接用瀏覽器開啟 [index.html](index.html) 檢視排版版本。
