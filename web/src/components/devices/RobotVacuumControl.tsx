
import { useEffect, useState } from "react";
import {
  BatteryCharging,
  Gauge,
  Home,
  Pause,
  Play,
  RotateCcw,
  Ruler,
  Zap,
} from "lucide-react";
import type { RobotVacuumState } from "../../types";

type Action = "start" | "pause" | "dock" | "mode";

const statusNames: Record<string, string> = {
  docked: "停靠中",
  charging: "充電中",
  cleaning: "清掃中",
  paused: "已暫停",
  returning: "返回充電座",
};

const modeNames: Record<string, string> = {
  quiet: "安靜模式",
  standard: "標準模式",
  strong: "強力模式",
};

export default function RobotVacuumControl({
  state,
  fresh = false,
  busy,
  onRefresh,
}: {
  state: RobotVacuumState | null;
  fresh?: boolean;
  busy: boolean;
  onRefresh?: () => void;
}) {
  const [working, setWorking] = useState(false);
  const [message, setMessage] = useState("");
  const [mode, setMode] = useState<RobotVacuumState["mode"]>(
    state?.mode ?? "standard",
  );

  const online = Boolean(state && fresh);
  const disabled = busy || working || !online;

  useEffect(() => {
    if (state?.mode) setMode(state.mode);
  }, [state?.mode]);

  const battery = state
    ? Math.max(0, Math.min(100, state.battery))
    : 0;

  const progress = state
    ? Math.max(0, Math.min(100, state.progress))
    : 0;

  const send = async (
    action: Action,
    value?: string,
  ): Promise<boolean> => {
    setWorking(true);
    setMessage("");

    try {
      const response = await fetch("/api/robot-vacuum/control", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          action,
          ...(value === undefined ? {} : { value }),
        }),
      });

      const result = await response.json().catch(() => ({}));

      if (!response.ok) {
        throw new Error(
          typeof result.detail === "string"
            ? result.detail
            : "控制指令執行失敗",
        );
      }

      const requestId =
        typeof result.request_id === "string" ? result.request_id : null;
      if (requestId) {
        setMessage("指令已排入佇列，等待掃地機器人確認…");
        const deadline = Date.now() + 8000;
        while (Date.now() < deadline) {
          await new Promise((resolve) => setTimeout(resolve, 350));
          const reqRes = await fetch(`/api/requests/${encodeURIComponent(requestId)}`);
          if (!reqRes.ok) continue;
          const reqData = await reqRes.json().catch(() => null);
          if (!reqData) continue;
          if (reqData.status === "done") {
            setMessage(
              typeof reqData.result === "string" && reqData.result
                ? reqData.result
                : "掃地機器人已確認指令。",
            );
            onRefresh?.();
            return true;
          }
          if (reqData.status === "error") {
            throw new Error(
              typeof reqData.result === "string" && reqData.result
                ? reqData.result
                : "掃地機器人執行指令失敗",
            );
          }
        }
      }

      setMessage("指令已排入佇列，設備狀態將自動更新。");
      onRefresh?.();
      return true;
    } catch (error) {
      setMessage(
        error instanceof Error
          ? error.message
          : "無法連線至掃地機器人",
      );
      return false;
    } finally {
      setWorking(false);
    }
  };

  const changeMode = async (next: RobotVacuumState["mode"]) => {
    if (next === mode) return;

    if (await send("mode", next)) {
      setMode(next);
    }
  };

  const isCleaning = state?.status === "cleaning";
  const isReturning = state?.status === "returning";
  const isDocked =
    state?.status === "docked" ||
    state?.status === "charging";

  // returning 代表目前回充流程尚未結束；使用者仍可明確下達開始清掃，
  // 由後端將狀態從 returning 切回 cleaning，避免卡住時開始按鈕永久停用。
  const canStart =
    !!state &&
    battery >= 10;

  return (
    <section className="robot-vacuum-control">

      {/* 設備連線狀態 */}
      <div
        className={`rv-status ${online ? "is-online" : "is-waiting"}`}
      >
        <span className="rv-status-dot" />

        <div className="rv-status-info">
          <strong>
            {online ? "設備資料已取得" : state ? "設備離線" : "等待設備資料"}
          </strong>
          <span>
            {online && state
              ? statusNames[state.status] ?? "狀態未知"
              : state
                ? "設備回報已過期，請確認掃地機器人服務與 MQTT 連線"
                : "尚未取得掃地機器人的狀態"}
          </span>
        </div>

        <span className="rv-status-tag">
          {online ? "ONLINE" : state ? "OFFLINE" : "WAITING"}
        </span>
      </div>

      {/* 設備數據 */}
      <div className="rv-section-heading">
        <span>設備即時數據</span>
        <span>LIVE DATA</span>
      </div>

      <div className="rv-metrics">

        {/* 電池 */}
        <div className="rv-metric-card">
          <div className="rv-metric-heading">
            <span className="rv-metric-icon battery">
              <BatteryCharging size={19} />
            </span>
            <span>電池電量</span>
          </div>

          <div className="rv-metric-value">
            {state ? Math.round(battery) : "—"}
            <small>%</small>
          </div>

          <div className="rv-progress-track">
            <div
              className="rv-progress-fill battery-fill"
              style={{ width: `${battery}%` }}
            />
          </div>

          <span className="rv-metric-caption">
            {state
              ? battery >= 80
                ? "電量充足"
                : battery >= 30
                  ? "電量正常"
                  : "電量偏低"
              : "等待回報"}
          </span>
        </div>

        {/* 清掃進度 */}
        <div className="rv-metric-card">
          <div className="rv-metric-heading">
            <span className="rv-metric-icon progress">
              <Gauge size={19} />
            </span>
            <span>清掃進度</span>
          </div>

          <div className="rv-metric-value">
            {state ? Math.round(progress) : "—"}
            <small>%</small>
          </div>

          <div className="rv-progress-track">
            <div
              className="rv-progress-fill cleaning-fill"
              style={{ width: `${progress}%` }}
            />
          </div>

          <span className="rv-metric-caption">
            {state
              ? isCleaning
                ? "正在清掃"
                : "目前進度"
              : "等待回報"}
          </span>
        </div>

        {/* 清掃面積 */}
        <div className="rv-metric-card">
          <div className="rv-metric-heading">
            <span className="rv-metric-icon area">
              <Ruler size={19} />
            </span>
            <span>已清掃面積</span>
          </div>

          <div className="rv-metric-value">
            {state ? state.cleaned_area_m2.toFixed(1) : "—"}
            <small>m²</small>
          </div>

          <span className="rv-metric-caption">
            累計清掃範圍
          </span>
        </div>

        {/* 即時功率 */}
        <div className="rv-metric-card">
          <div className="rv-metric-heading">
            <span className="rv-metric-icon power">
              <Zap size={19} />
            </span>
            <span>即時功率</span>
          </div>

          <div className="rv-metric-value">
            {state ? Math.round(state.power_w) : "—"}
            <small>W</small>
          </div>

          <span className="rv-metric-caption">
            目前耗電功率
          </span>
        </div>
      </div>

      {/* 清掃模式 */}
      <div className="rv-control-section">
        <div className="rv-section-heading">
          <span>清掃模式</span>
          <span>MODE SETTINGS</span>
        </div>

        <select
          className="rv-mode-select"
          value={mode}
          disabled={disabled}
          onChange={(event) =>
            void changeMode(
              event.target.value as RobotVacuumState["mode"],
            )
          }
        >
          <option value="quiet">節能模式</option>
          <option value="standard">標準模式</option>
          <option value="strong">強力模式</option>
        </select>

        <div className="rv-mode-description">
          目前選擇：{modeNames[mode]}
        </div>
      </div>

      {/* 操作按鈕 */}
      <div className="rv-control-section">
        <div className="rv-section-heading">
          <span>設備操作</span>
          <span>CONTROLS</span>
        </div>

        <div className="rv-actions">
          {isCleaning ? (
            <button
              className="rv-button rv-primary"
              disabled={disabled}
              onClick={() => void send("pause")}
            >
              <Pause size={17} />
              暫停清掃
            </button>
          ) : (
            <button
              className="rv-button rv-primary"
              disabled={disabled || !canStart}
              onClick={() => void send("start")}
            >
              <Play size={17} />
              開始清掃
            </button>
          )}

          <button
            className="rv-button rv-secondary"
            // 回充是復原操作：即使狀態資料尚未載入或其他設備 busy，也允許送出。
            // 僅在本機正在送出指令，或已確認停靠／充電時停用。
            disabled={working || isDocked}
            onClick={() => void send("dock")}
          >
            <Home size={17} />
            {isReturning ? "正在返回充電座" : "返回充電座"}
          </button>
        </div>

        {state && battery < 10 && (
          <p className="rv-warning">
            電量低於 10%，請先為設備充電。
          </p>
        )}
      </div>

      {/* 操作訊息 */}
      {message && (
        <div
          className="rv-message"
          role="status"
        >
          {message}
        </div>
      )}

      {/* 底部說明 */}
      <div className="rv-footer">
        <RotateCcw size={15} />
        <span>
          設備狀態由本機 API 更新，通常每 4 秒同步一次。
        </span>
      </div>

    </section>
  );
}
