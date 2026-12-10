---
title: Smart Home Energy & 3D Living Room
emoji: 🏠
colorFrom: blue
colorTo: green
sdk: gradio
sdk_version: 5.49.1
python_version: "3.12"
app_file: app.py
pinned: false
---

# 基於多代理Agent、Matter 與 MQTT 之情境感知智慧家庭能源管理系統

產品展示名稱：**日常之間：家庭能源助理與 3D 智慧客廳**

本專案建置結合 **階層式多代理（Multi-Agent）**、**標準 MCP 協定**、**狀態同步型 3D 數位孿生** 與 **地端 AI（vLLM LLM + Whisper ASR）** 的智慧家庭能源管理原型。使用者可在 3D 智慧客廳與室外庭園場景中，以自然語言、瀏覽器語音或設備抽屜操作 **7 台虛擬設備**——冷氣（`ac-1`）、洗衣機（`washer-1`）、智慧燈泡（`bulb-1`）、智慧電視（`tv-1`）、智慧窗簾（`curtain-1`）、電風扇（`fan-1`）與掃地機器人（`robot-vacuum-1`），並檢視全屋用電計費、台電三方案增量估算、日夜自動照明與系統診斷紀錄。

## 功能重點

- **狀態同步型數位孿生**：7 台獨立虛擬設備與各自 SQLite 經常駐 Controller 寫入 `hems.sqlite3` 並驅動 3D 客廳；全數支援 MQTT，Matter Bridge（Endpoint 2–6）涵蓋冷氣、洗衣機、燈泡、窗簾與電視，電風扇與掃地機器人目前僅走 MQTT。
- **多代理與 MCP 權限**：Main Agent 與 7 個設備子代理透過官方 Python `mcp` SDK（`SmartHomeMCPServer`）依 `device_capabilities.json` 強制實施角色權限邊界。
- **地端 vLLM／Azure 備援與語音**：採 vLLM 優先、Azure OpenAI 自動備援雙層路由，並串接 Whisper ASR（瀏覽器錄音轉 16 kHz WAV）；無模型設定時仍支援確定性快速指令與完整 UI 表單操作。
- **全屋用電與台電費率**：7 台設備皆併入 `device_energy` 每小時全屋計量與台電三方案增量費用估算，於 `/api/energy` 與用電紀錄頁呈現各設備功率與累計用電。
- **日夜自動照明**：`LightingRuleRunner` 整合至背景迴圈、`GET /api/lighting` 與設定頁，支援日夜自動切換與手動覆寫至下一時段邊界。
- **核准與恢復機制**：高影響排程須經版本化核准，操作具冪等識別碼且須收到設備回報才標示完成，重整或關閉瀏覽器不中斷背景控制。

## 架構

| 元件 | 責任 |
|---|---|
| React SPA（`web/src/`） | React 19 + R3F 3D 智慧客廳與庭園、75%／25% CopilotKit v2 對話與語音輸入、設備抽屜、用電／設定／診斷分頁 |
| FastAPI（`127.0.0.1:8502`，`http_api/`） | 同源 REST／AG-UI SSE、MCP JSON-RPC 2.0（`POST /api/mcp`）、語音轉寫（`POST /api/asr/transcribe`）與 Runtime 反向代理 |
| Copilot Runtime（`127.0.0.1:8503`，`web/runtime/`） | `home` Agent discovery、AG-UI 串流與語音轉寫轉接，不保存家庭業務狀態 |
| MCP Server（`agents/mcp/server.py`） | 官方 `mcp` SDK 協定層（HTTP／stdio），依 `device_capabilities.json` 控管各角色 Tools 與 `home://`／`device://` Resources |
| Agents／Controllers／Devices（`agents/`、`control/`、`devices/`） | Main Agent 與 7 個設備子代理委派與共用預算；7 組常駐 Controller 與獨立虛擬設備程序處理佇列、排程與對帳恢復 |
| Transport（`transport/`、`matter/`） | 全屋 7 台設備共用 MQTT（Mosquitto）；Matter（`@matter/main` Controller／Bridge Endpoint 2–6）支援冷氣、洗衣機、燈泡、窗簾與電視 |
| SQLite（`storage/repository.py`，schema v5） | 持久化任務與版本核准、請求佇列、對話與可重播 AG-UI 事件、設備快照、動作生命週期、`device_energy` 與稽核日誌 |

- **高影響排程（冷氣／洗衣機）**：子代理僅能提出計畫，須由使用者經版本化核准與費用上限檢查後，Controller 才派發設備命令。
- **即時與排程設備（燈泡／電視／窗簾／風扇／掃地機器人）**：經對應子代理（MCP）或控制抽屜入列 `/api/requests`，收到設備確認回報才完成並呈現聊天室回執卡。
- **斷線與重整韌性**：請求具冪等識別碼，頁面重整自 SQLite 還原對話與設備狀態，關閉瀏覽器不中止背景控制器。

## 快速啟動

需求：Python 3.12+、Node.js 22.15+、Docker Desktop（Linux containers，本機 Mosquitto Broker）；Matter 模式另需執行 `npm.cmd ci --prefix matter`。

```powershell
cd D:\lab_project\smart-home-energy
py -3.12 -m venv .venv                                          # 1. 建立虛擬環境
.\.venv\Scripts\python.exe -m pip install -e ".[web,test]"      #    安裝 Python 依賴
if (-not (Test-Path .env)) { Copy-Item .env.example .env }      # 2. 建立 .env 設定檔
npm.cmd ci --prefix web; npm.cmd run build --prefix web         # 3. 安裝並建置前端
.\scripts\start.cmd                                             # 4. 一鍵啟動（瀏覽 http://127.0.0.1:8502）
.\scripts\stop.ps1 -StopBroker                                  # 5. 停止全部服務
```

- 已有本機 Broker 時可改執行 `.\scripts\start.ps1 -NoBroker`（連接埠可用 `-ApiPort`、`-RuntimePort` 調整）。
- 切換 Matter Bridge 模式可執行 `.\scripts\start.ps1 -Transport matter`（僅涵蓋 Endpoint 2–6，風扇與掃地機器人仍走 MQTT）。

## 設定

- 首次啟動前須複製 [.env.example](.env.example) 為 `.env`；若 `VLLM_*` 與 `AZURE_OPENAI_*` 全部留白，系統以無模型模式啟動（保留確定性快速指令與 UI 表單操作）。
- 串接 vLLM 時 `VLLM_BASE_URL` 必須以 `/v1` 結尾；串接 Azure OpenAI 時 `AZURE_OPENAI_ENDPOINT` 必須使用 `https://` 且三個欄位皆須填齊；同一組設定只填部分欄位會報錯。
- 其餘 MQTT、各設備 SQLite 路徑、Agent 預算（總計上限 300 秒、單次上限 120 秒）、模擬電價與 Matter 參數見 [.env.example](.env.example)。

## 開發與測試

```powershell
npm.cmd test --prefix web
npm.cmd run build --prefix web
.\.venv\Scripts\python.exe -m pytest
```

API 文件位於 `http://127.0.0.1:8502/api/docs`；測試預設使用假模型與暫存 SQLite，opt-in 真實模型與傳輸驗收步驟見 [VALIDATION.md](docs/VALIDATION.md)。

## 文件索引

- [更新紀錄](changelog.md) ｜ [專題總覽](docs/PROJECT_OVERVIEW.md) ｜ [待處理工作](docs/PENDING_WORK.md) ｜ [家庭助理操作](docs/ASSISTANT_UI.md)
- [3D 智慧客廳](docs/LIVING_ROOM_3D.md) ｜ [離線照明規則](docs/OFFLINE_LIGHTING.md) ｜ [第二階段指南](docs/PHASE2_GUIDE.md) ｜ [驗收紀錄](docs/VALIDATION.md)

## 程式結構

```text
src/smart_home_energy/
  agents/          Main Agent、7 個設備子代理、MCP Server、Provider 路由與角色權責
  http_api/        FastAPI REST、AG-UI SSE、MCP 端點、Whisper ASR 與 Runtime 反向代理
  control/         7 台設備常駐控制器與日夜自動照明背景執行器（Execution Boundary）
  devices/         7 台虛擬設備領域模型與獨立模擬服務（ac/washer/bulb/tv/curtain/fan/robot_vacuum）
  storage/         SQLite 持久化層（schema v5）、任務版本、對話事件與 device_energy
  transport/       MQTT 與 Matter 共用傳輸抽象與模擬發佈工具
  core/            共用設定、領域模型、全屋用電、台電費率與離線研究工具
  data/            台電費率、離峰日曆與角色權責靜態 JSON
web/src/           React 19 + R3F 3D 客廳、對話卡片、設備面板、分頁與前端測試
web/runtime/       TypeScript Copilot Runtime 與 Python Agent／ASR 轉接服務
matter/            Node Matter Controller 與 Bridge（Endpoint 2–6：洗衣、冷氣、燈泡、窗簾、電視）
tests/             Python 領域模型、API、MCP、Multi-Agent、能源計量與傳輸測試
```
