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

本專案建置一套結合 **階層式多代理（Multi-Agent）**、**標準 MCP 協定**、**狀態同步型 3D 數位孿生** 與 **地端 AI（vLLM LLM + ASR）** 的智慧家庭能源管理原型。使用者可在 3D 智慧客廳與室外庭園場景中，以自然語言文字、瀏覽器語音輸入或左側設備抽屜操作 **5 台虛擬設備**——冷氣（`ac-1`）、洗衣機（`washer-1`）、智慧燈泡（`bulb-1`）、智慧電視（`tv-1`，支援 3D 即時 YouTube 頻道播放）與智慧窗簾（`curtain-1`，支援邏輯時鐘每日排程），並檢視台電三方案增量用電估算、日夜自動照明規則與完整系統診斷紀錄。

系統核心聚焦於 **設備控制的安全邊界與可恢復性**：
- **狀態同步型數位孿生（Digital Twin）**：後端 5 台設備（冷氣、洗衣機、智慧燈泡、智慧窗簾、智慧電視）皆以獨立虛擬設備程序與各自 SQLite 運行，透過 **MQTT／Matter（Endpoint 2–6）** 雙軌傳輸回報狀態，由常駐 Controller 寫入 `hems.sqlite3` 並統一計算 10 秒新鮮度；前端定期輪詢 `/api/home` 統一驅動 3D 客廳（燈光色溫亮度、冷氣／洗衣狀態、動態開合窗簾、3D 電視畫面與 OSD、日夜光影與庭園柱燈）與操作面板，所有設備動作均須收到設備確認回報才標示完成。
- **地端 LLM 與語音串接**：支援以 **vLLM**（OpenAI 相容 API）串接地端或區網大型語言模型，並保留 **Azure OpenAI** 自動備援；同時串接Whisper ASR，讓瀏覽器錄音自動轉為 16 kHz 單聲道 WAV 上傳辨識。無模型設定時仍保留確定性快速指令與完整 UI 表單操作。
- **標準 MCP 與 AG-UI 整合**：後端導入官方 Python `mcp` SDK（`SmartHomeMCPServer`），依 `device_capabilities.json` 強制實施角色權限邊界；前端採用 React 19／React Three Fiber 與 CopilotKit v2 75%／25% 並排側邊欄，Copilot Runtime 僅負責 AG-UI 事件與語音轉寫轉接，對話、任務、核准與設備執行均由 Python／SQLite 作為唯一權威來源。

延伸閱讀與進度文件：
- 研究目標與系統背景見[專題總覽](docs/PROJECT_OVERVIEW.md)（歷史基線），待處理項目見[待處理工作](docs/PENDING_WORK.md)。
- P1 日夜自動照明規則（不含人體感應）已接入 Controller 背景迴圈、REST API（`GET /api/lighting`）與「偏好設定 › 自動照明」介面；離線量測可執行 `python -m smart_home_energy.core.research --repeats 10 --output artifacts/research`，使用方式見[離線照明規則](docs/OFFLINE_LIGHTING.md)。

## 主要設計

| 元件 | 責任 |
|---|---|
| React SPA（`web/src/`） | React 19 + R3F 3D 智慧客廳與室外庭園、嵌入式 3D YouTube 電視、動態落地窗簾、晝夜時間控制、75%／25% 抗擠壓佈局、CopilotKit v2 對話與 16 kHz WAV 語音輸入、設備抽屜，以及用電、偏好／自動照明、費率與系統診斷分頁 |
| FastAPI（`127.0.0.1:8502`，`http_api/`） | 同源 REST／AG-UI SSE API、標準 MCP JSON-RPC 2.0 端點（`POST /api/mcp`、`GET /api/mcp/manifest`）、語音轉寫（`POST /api/asr/transcribe`）、電視／窗簾相容路由、SQLite 狀態讀取與 Copilot Runtime 反向代理 |
| Copilot Runtime（`127.0.0.1:8503`，`web/runtime/`） | `home` Agent discovery、CopilotKit 連線與事件串流轉接（`PythonBackedRunner`），以及語音轉寫轉接（`PythonBackedTranscriptionService`）；不保存家庭業務狀態 |
| SmartHomeMCPServer（`agents/mcp/server.py`） | 官方 `mcp` SDK 協定層（支援 HTTP JSON-RPC 2.0 與 stdio），依據 `device_capabilities.json` 強制控管 6 種角色的 Role-Scoped Tools 與 `home://`／`device://` Resources 權限邊界 |
| Python 多代理與常駐控制（`agents/`、`control/`、`devices/`） | Main Agent 與 7 個設備子代理（Washer／AC／Light／TV／Curtain／Fan／Robot Vacuum）階層委派與共用預算（預設 15 次／120 秒）；常駐控制器群（Washer／AC／Bulb／TV／Curtain／Fan／Robot Vacuum Controller + `LightingRuleRunner`）處理請求佇列、版本化核准、邏輯時鐘排程、燈泡指令取代仲裁與對帳恢復 |
| 通訊傳輸與虛擬設備（`transport/`、`matter/`） | 全屋 5 台設備（冷氣、洗衣、燈泡、窗簾、電視）共用 MQTT（Mosquitto）與 Matter（`@matter/main` Controller／Bridge Endpoint 2–6）雙傳輸抽象；各自獨立虛擬設備程序維護專屬 SQLite 並回報遙測與命令結果 |
| SQLite 持久化（`storage/repository.py`，schema v5） | 保存版本化任務與核准、持久化請求佇列、對話訊息與逐訊框可重播 AG-UI 事件、設備快照、燈泡與設備動作生命週期、能耗區段、工具呼叫紀錄與完整稽核日誌 |

**控制邊界與恢復機制：**
- **高影響排程（冷氣／洗衣機）**：子代理僅能提出計畫，須由使用者於計畫卡或設備抽屜各自核准（含版本樂觀鎖與費用上限驗證），Controller 才會依時程派發 MQTT／Matter 命令。
- **即時與自動化設備（燈泡／電視／窗簾）**：明確燈泡指令經 Light Agent 入列並依新舊順序仲裁，收到設備回報才確認完成，並與日夜自動照明協作（手動操作自動覆寫至下一時段邊界）；電視與窗簾透過階層式子代理（MCP）或控制抽屜進入 `/api/requests` 持久化佇列執行，並於聊天室呈現回執卡。
- **斷線與重整韌性**：所有操作具冪等識別碼（重送不建立重複需求），重新整理頁面會從 SQLite 還原對話與設備狀態，關閉瀏覽器不會中止 Python 背景控制與排程工作。

## 快速啟動（安裝與啟動）

需求：Python 3.12+、Node.js 22.15+、Docker Desktop（Linux containers，用於本機 Mosquitto MQTT Broker）。Matter 傳輸另需 Node Matter 依賴。

```powershell
cd D:\lab_project\smart-home-energy

# 1. 建立 Python 虛擬環境並安裝依賴（含 FastAPI、官方 mcp SDK 與測試套件）
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[web,test]"

# 2. 建立 .env 設定檔（首次啟動必備，詳見下方「.env 環境變數設定說明」）
if (-not (Test-Path .env)) { Copy-Item .env.example .env }

# 3. 安裝前端依賴並打包 React 3D 客廳靜態檔
npm.cmd ci --prefix web
npm.cmd run build --prefix web

# 4. 一鍵啟動所有背景服務（Mosquitto、虛擬設備、Controller、FastAPI 8502、Copilot Runtime 8503）
.\scripts\start.cmd
# 開啟瀏覽器訪問：http://127.0.0.1:8502

# 5. 展示完成後停止服務：
.\scripts\stop.ps1 -StopBroker
```

啟動腳本預設啟動 Broker、虛擬冷氣／洗衣／燈泡、Controller、FastAPI／React 與 Copilot Runtime。`start.cmd` 會自動使用 PowerShell 7（若未安裝則使用 Windows PowerShell 5.1），並只對這次啟動程序套用 `ExecutionPolicy Bypass`，避免下載檔案的簽章政策阻擋啟動。已有 Broker 時加 `-NoBroker`；選用 Matter 時加 `-Transport matter` 並先執行 `npm.cmd ci --prefix matter`。入口連接埠可用 `-ApiPort` 與 `-RuntimePort` 設定；舊 `-With3D` 參數保留相容，但不再切換介面。

日誌與服務程序紀錄位於 `artifacts/runtime/`。停止腳本會核對程序 ID、執行檔與啟動時間；SQLite 與 Matter 配對資料會保留。設備執行途中停止設備服務時，下次啟動會依原有規則回報需查核的狀態。

## `.env` 環境變數設定說明

啟動腳本 `scripts/start.ps1` 會強制檢查專案根目錄是否存在 `.env`。首次啟動前請先由範本複製：

```powershell
Copy-Item .env.example .env
```

以下為 `.env` 各區塊設定說明（完整範本見 [.env.example](.env.example)）：

### 1. MQTT 與資料庫路徑（必要基礎設定）

預設值可直接搭配本機 Docker Mosquitto（`127.0.0.1:1883`）運作，無須修改即可啟動：

```dotenv
MQTT_HOST=127.0.0.1
MQTT_PORT=1883
MQTT_TOPIC=home/energy/ac
HEMS_MQTT_ROOT=home/hems

# 控制端與各虛擬設備必須使用獨立的 SQLite 檔案（HEMS_DB 與 HEMS_DEVICE_DB 不可相同）
HEMS_DB=artifacts/hems.sqlite3
HEMS_DEVICE_DB=artifacts/washer.sqlite3
HEMS_AC_DB=artifacts/ac.sqlite3
HEMS_BULB_DB=artifacts/bulb.sqlite3
```

### 2. AI 語言模型設定（vLLM 主用／Azure OpenAI 備援）

系統採用 **vLLM 優先、Azure OpenAI 備援** 的雙層模型路由：
- **情境 A：無模型模式（預設全留白）**
  若 `VLLM_*` 與 `AZURE_OPENAI_*` 全部留白，系統仍可正常啟動！此時家庭助理支援**無模型確定性快速指令**（如明確冷氣溫度／時間、關閉冷氣、燈泡亮度／色溫調整、電視與窗簾控制），且 3D 客廳所有設備抽屜與排程表單皆可完整操作。
- **情境 B：串接地端或區網 vLLM（推薦）**
  `VLLM_BASE_URL` **必須以 `/v1` 結尾**；若伺服器未啟用 API Key 驗證，`VLLM_API_KEY` 可留白：
  ```dotenv
  VLLM_BASE_URL=http://127.0.0.1:8000/v1
  VLLM_API_KEY=
  VLLM_MODEL=Qwen/Qwen2.5-7B-Instruct
  ```
- **情境 C：串接 Azure OpenAI（可單獨使用或作為 vLLM 的自動備援）**
  `AZURE_OPENAI_ENDPOINT` **必須使用 `https://`**，且三個欄位皆須填寫完整：
  ```dotenv
  AZURE_OPENAI_ENDPOINT=https://your-resource.openai.azure.com
  AZURE_OPENAI_API_KEY=your-api-key
  AZURE_OPENAI_DEPLOYMENT=gpt-4o-mini
  ```
> **注意**：同一組模型設定（vLLM 或 Azure）若不啟用請**整組留白**；若只填寫部分欄位（例如填了 `VLLM_BASE_URL` 卻漏填 `VLLM_MODEL`），Agent 會回報設定不完整以防止誤連線。

### 3. Agent 共用預算與模擬電價參數

單次家庭對話的階層式 Multi-Agent 共用模型請求上限與時間預算（預設 15 次請求、總計 120 秒、單次 20 秒；可用 `AGENT_MAX_SECONDS`／`AGENT_REQUEST_SECONDS` 調高，上限為總計 300 秒、單次 120 秒，`AGENT_MAX_REQUESTS` 上限仍為 15）：

```dotenv
AGENT_MAX_REQUESTS=15
AGENT_MAX_SECONDS=120
AGENT_REQUEST_SECONDS=20

# 洗衣機各階段預設分鐘數、功率（W）與模擬尖離峰電價（NT$/kWh）
WASH_MINUTES=30
RINSE_MINUTES=15
SPIN_MINUTES=15
WASH_POWER_W=200
RINSE_POWER_W=100
SPIN_POWER_W=400
TARIFF_PEAK=6
TARIFF_OFFPEAK=2.5
```

### 4. 設備傳輸協定（MQTT／Matter）

預設走 `mqtt`；若以 `.\scripts\start.ps1 -Transport matter` 啟動 Matter Bridge 模式，會使用下列配對與儲存設定：

```dotenv
HEMS_TRANSPORT=mqtt
HEMS_MATTER_STORAGE=artifacts/matter
HEMS_MATTER_PORT=5540
HEMS_MATTER_DISCRIMINATOR=3840
HEMS_MATTER_PASSCODE=20202021
MATTER_LOG_LEVEL=error
```

## 開發檢查

```powershell
npm.cmd test --prefix web
npm.cmd run build --prefix web
.\.venv\Scripts\python.exe -m pytest
```

測試使用假模型、暫存 SQLite 與假傳輸；真實模型、MQTT 與 Matter 驗收應使用隔離設定。API 文件位於 `http://127.0.0.1:8502/api/docs`。

可另外執行 opt-in 全流程驗收：啟動專用 Broker 於 `127.0.0.1:18884`，並確認 `.env` 已設定真實模型，再執行：

```powershell
docker run --detach --name hems-copilot-e2e --publish 127.0.0.1:18884:1883 --mount "type=bind,source=$((Resolve-Path .\mosquitto\mosquitto.conf).Path),target=/mosquitto/config/mosquitto.conf,readonly" eclipse-mosquitto:2
.venv\Scripts\python.exe tests\copilotkit_live_smoke.py --mqtt-port 18884
docker rm --force hems-copilot-e2e
```

此測試會建立隔離 SQLite／Matter fabric，經 Copilot Runtime 呼叫模型、建立計畫卡，透過版本化 API 修改及核准，最後控制 Matter bridge 後的虛擬冷氣與洗衣設備；不連接實體家電。執行結果寫入 `artifacts/copilotkit-live-smoke.json`。完整驗收紀錄見 [VALIDATION.md](docs/VALIDATION.md)。

## 程式結構

```text
src/smart_home_energy/
  agents/                         Google Agent Design Pattern 核心層
    orchestrator.py               Main Agent 路由、共用預算與 5 台設備多代理協作
    runtime.py                    vLLM／Azure Provider 轉接與 SharedBudget 控管
    roles.py                      讀取並驗證 device_capabilities.json 角色權責表
    tools/
      washer_tools.py             Washer Agent 工具契約與權限邊界
      device_tools.py             AC／Washer 子代理共用設備工具
    specialists/
      washer_agent.py             Washer Agent session 與背景 worker
      light_agent.py              Light Agent 照明工具與色溫／亮度解析
      tv_agent.py                 TV Agent 工具與自然語言控制 session
      curtain_agent.py            Curtain Agent 工具與排程管理 session
    mcp/
      server.py                   官方 MCP SDK Server、Role-Scoped Tools／Resources 與 JSON-RPC 2.0 端點
  http_api/                       HTTP／AG-UI／ASR 介面層
    app.py                        FastAPI REST、AG-UI SSE、MCP 路由與 Runtime 同源代理
    schemas.py                    Pydantic Request／Response 驗證模型
    agui.py                       對話佇列、訊息持久化與 AG-UI 事件重播
    asr.py                        語音辨識端點與音訊轉寫
  control/                        常駐控制器與自動化規則（Execution Boundary）
    washer_controller.py          洗衣任務核准、設備命令確認與背景恢復
    ac_controller.py              冷氣任務排程執行與異常對帳
    bulb_controller.py            燈泡指令派發與回報確認
    tv_controller.py              電視指令處理與 SQLite 稽核紀錄
    curtain_controller.py         窗簾控制、排程觸發與稽核紀錄
    lighting_rules.py / lighting_runner.py
                                  日夜自動照明規則與背景執行器
  devices/                        虛擬設備領域模型與模擬服務
    ac/ (domain.py, service.py)   虛擬冷氣、室溫預測模型與遙測回報
    washer/ (service.py)          虛擬洗衣機、行程模擬與狀態回報
    bulb/ (domain.py, service.py) 虛擬燈泡與色溫／亮度轉換
    tv/ (service.py)              虛擬電視狀態、指令執行與同源 API Router
    curtain/ (service.py)         虛擬窗簾狀態、排程引擎與同源 API Router
  storage/                        狀態持久化層（Memory / Durable State）
    repository.py                 SQLite schema v4、任務版本、對話與持久化事件
    store.py                      即時遙測快取儲存
  transport/                      通訊傳輸層（MQTT／Matter）
    base.py / mqtt.py / matter.py MQTT 與 Matter 共用設備傳輸抽象
    publisher.py / simulator.py   冷氣遙測模擬與發佈工具
  core/                           共用設定、領域邏輯、費率與研究工具
    paths.py / config.py / models.py / domain.py / tariffs.py / defaults.py / service_lock.py / research.py
  data/                           台電費率、日曆與角色權責靜態 JSON 資料

web/src/                          React 19 + TypeScript + R3F 前端 SPA
  App.tsx / main.tsx              應用程式入口、頁籤導覽、抽屜與 CopilotSidebar 整合
  components/
    assistant/                    對話卡片（ProposalCard／Light／TV／CurtainActionCard）與語音輸入
    devices/                      設備控制面板（DevicePanel／PlanForm／TVControl／CurtainControl）
    controls/                     晝夜時間控制列（DayNightControls）
  scene/                          3D 智慧客廳場景（Scene／OutdoorScene／TVScreen／CurtainPanels）
  pages/                          系統分頁（EnergyView／SettingsView／DiagnosticsView／useResource）
  hooks/                          資料輪詢與指令佇列 Hook（useHome／useLighting／useCommands）
  services/                       API 請求封裝與錯誤處理（api.ts）
  utils/                          純函式工具與單元測試（dayNight／audioWav）
  types/                          共用 TypeScript 型別與時間格式化（index.ts）
  styles/                         全域與窗簾樣式表（style.css／curtain.css）
web/runtime/server.ts             TypeScript Copilot Runtime 與 Python AgentRunner
matter/                           Node Matter controller 與 bridge
tests/                            Python domain、API、MCP、Agent 與傳輸測試
```

操作說明與驗收紀錄見 [家庭助理操作](docs/ASSISTANT_UI.md)、[3D 智慧客廳](docs/LIVING_ROOM_3D.md)、[第二階段指南](docs/PHASE2_GUIDE.md) 及 [驗收紀錄](docs/VALIDATION.md)。
