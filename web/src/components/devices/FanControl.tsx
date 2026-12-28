import { useEffect, useState, type FormEvent } from "react";
import {
  Fan,
  Power,
  Wind,
  RefreshCw,
  Clock,
  Bot,
  Send,
  CheckCircle2,
} from "lucide-react";

import type { FanState } from "../../types";

type FanMode = "normal" | "natural" | "sleep";
type SubmitFn = (kind: string, payload: Record<string, unknown>) => void;

interface FanControlProps {
  deviceId?: "fan-1" | "fan-2";
  fanState?: FanState | null;
  submit?: SubmitFn;
  busy?: boolean;
  onRefresh?: () => void;
}

const MODE_LABELS: Record<FanMode, string> = {
  normal: "一般風",
  natural: "自然風",
  sleep: "睡眠風",
};

/** 面板指令補上目前這台的編號；「2 檔」「一般風」「1 小時」的數字不算指定編號。 */
export function withFanTarget(text: string, deviceId: string): string {
  const hasTarget =
    /[12一二]\s*號|第\s*[12一二]\s*台|fan-[12]|兩台|兩支|全部|所有電風扇|都開|都關/i.test(text);
  return hasTarget ? text : `${deviceId === "fan-2" ? "2號電風扇" : "1號電風扇"}：${text}`;
}

async function runViaMainAgent(
  text: string,
  onProgress: (msg: string) => void,
  deviceId: string = "fan-1",
): Promise<string> {
  const runId = `fan-${crypto.randomUUID()}`;
  const messageId = `msg-${runId}`;
  const content = withFanTarget(text, deviceId);

  const response = await fetch("/api/assistant/ag-ui", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
    },
    body: JSON.stringify({
      threadId: "home",
      runId,
      state: {},
      messages: [{ id: messageId, role: "user", content }],
      tools: [],
      context: [],
      forwardedProps: {},
    }),
  });

  if (!response.ok) {
    let detail = "Main Agent 請求失敗";
    try {
      const err = await response.json();
      if (typeof err?.detail === "string") detail = err.detail;
    } catch {
      // ignore
    }
    throw new Error(detail);
  }

  const reader = response.body?.getReader();
  if (!reader) return "已送交 Main Agent 處理";

  const decoder = new TextDecoder();
  let buffer = "";
  let reply = "";
  let runError = "";

  const processChunk = (rawBlock: string) => {
    const dataLines = rawBlock
      .split(/\r?\n/)
      .filter((line) => line.startsWith("data:"))
      .map((line) => line.slice(5).trim());
    if (dataLines.length === 0) return;
    try {
      const evt = JSON.parse(dataLines.join("\n")) as Record<string, unknown>;
      const type = String(evt.type ?? "");
      if (type === "CUSTOM" && evt.name === "assistant_progress") {
        const val = evt.value as { text?: string } | undefined;
        if (val?.text) onProgress(val.text);
      } else if (type === "TEXT_MESSAGE_CONTENT" && typeof evt.delta === "string") {
        reply += evt.delta;
      } else if (type === "RUN_ERROR" && typeof evt.message === "string") {
        runError = evt.message;
      }
    } catch {
      // ignore
    }
  };

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split(/\r?\n\r?\n/);
    buffer = parts.pop() ?? "";
    for (const part of parts) processChunk(part);
  }
  if (buffer.trim()) processChunk(buffer);

  if (runError && !reply) throw new Error(runError);
  return reply.trim() || "Fan Agent 已完成電風扇指令。";
}

export default function FanControl({
  deviceId = "fan-1",
  fanState,
  submit,
  busy: externalBusy = false,
  onRefresh,
}: FanControlProps) {
  const [power, setPower] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [oscillate, setOscillate] = useState(false);
  const [mode, setMode] = useState<FanMode>("normal");
  const [timerMinutes, setTimerMinutes] = useState(0);
  const [command, setCommand] = useState("");
  const [localBusy, setLocalBusy] = useState(false);
  const [message, setMessage] = useState(
    "你好！操作會經由 FanController 寫入控制佇列並等待 MQTT 狀態確認。",
  );
  const [history, setHistory] = useState<string[]>([]);

  const busy = externalBusy || localBusy;

  const notify = (text: string) => {
    setMessage(text);
    setHistory((old) => [text, ...old].slice(0, 4));
  };

  const dispatchControl = (payload: Record<string, unknown>) => {
    if (submit) {
      submit("set_fan", { device_id: deviceId, ...payload });
      return;
    }
    void fetch("/api/commands", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        request_id: `fan-ui-${crypto.randomUUID()}`,
        kind: "set_fan",
        payload: { device_id: deviceId, ...payload },
      }),
    })
      .then(() => onRefresh?.())
      .catch(() => notify("無法連線至電風扇控制服務"));
  };

  useEffect(() => {
    if (!fanState) return;
    if (typeof fanState.power === "boolean") setPower(fanState.power);
    if (typeof fanState.speed === "number") setSpeed(fanState.speed);
    if (typeof fanState.oscillate === "boolean") setOscillate(fanState.oscillate);
    if (typeof fanState.mode === "string") setMode(fanState.mode);
    if (typeof fanState.timer_minutes === "number") setTimerMinutes(fanState.timer_minutes);
  }, [fanState]);

  const togglePower = () => {
    const next = !power;
    setPower(next);
    if (!next) setTimerMinutes(0);
    dispatchControl({ power: next });
    notify(next ? `電風扇已開啟（${speed} 檔）。` : "電風扇已關閉。");
  };

  const changeSpeed = (nextSpeed: number) => {
    setPower(true);
    setSpeed(nextSpeed);
    dispatchControl({ power: true, speed: nextSpeed });
    notify(`風速已切換為 ${nextSpeed} 檔。`);
  };

  const toggleOscillate = () => {
    const next = !oscillate;
    setPower(true);
    setOscillate(next);
    dispatchControl({ power: true, oscillate: next });
    notify(next ? "已開啟左右擺頭。" : "已停止左右擺頭。");
  };

  const changeMode = (nextMode: FanMode) => {
    setPower(true);
    setMode(nextMode);
    if (nextMode === "sleep") setSpeed(1);
    dispatchControl({ power: true, mode: nextMode });
    notify(`已切換為${MODE_LABELS[nextMode]}模式。`);
  };

  const changeTimer = (mins: number) => {
    if (!power) {
      notify("請先開啟電風扇，再設定定時關機。");
      return;
    }
    setTimerMinutes(mins);
    dispatchControl({ timer_minutes: mins });
    notify(mins > 0 ? `已設定 ${mins} 分鐘後自動關機。` : "已取消定時關機。");
  };

  const executeCommand = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const text = command.trim();
    if (!text || busy) return;

    setLocalBusy(true);
    setCommand("");
    setMessage("正在透過 Fan Agent 處理…");
    try {
      const reply = await runViaMainAgent(text, (progress) => setMessage(progress), deviceId);
      notify(reply);
      onRefresh?.();
    } catch (error: unknown) {
      notify(error instanceof Error ? error.message : "無法連線至服務");
    } finally {
      setLocalBusy(false);
    }
  };

  const watts = fanState?.power_w ?? 0;

  return (
    <div className="tv-control">
      <div className={`tv-status-strip ${power ? "is-on" : ""}`}>
        <CheckCircle2 size={15} />
        <span>
          {power
            ? `運轉中 · ${speed} 檔 · ${MODE_LABELS[mode]}${oscillate ? " · 擺頭" : ""} · ${watts.toFixed(0)}W`
            : "待機中 · 尚未開啟電風扇"}
        </span>
      </div>

      <section className="tv-section">
        <div className="tv-section-title">
          <div>
            <span className="tv-eyebrow">POWER</span>
            <h3>電風扇電源</h3>
          </div>
          <span className={`tv-badge ${power ? "is-on" : ""}`}>
            {power ? "開啟" : "關閉"}
          </span>
        </div>

        <button
          type="button"
          disabled={busy}
          className={`tv-power-button ${power ? "is-on" : ""}`}
          onClick={togglePower}
        >
          <Power size={18} />
          {power ? "關閉電風扇" : "開啟電風扇"}
        </button>
      </section>

      <section className="tv-section">
        <div className="tv-section-title">
          <div>
            <span className="tv-eyebrow">FAN SPEED</span>
            <h3>風速檔位</h3>
          </div>
          <span className="tv-current-input">{speed} 檔</span>
        </div>

        <div className="tv-input-grid">
          {[1, 2, 3, 4, 5].map((lv) => (
            <button
              key={lv}
              type="button"
              disabled={busy}
              className={power && speed === lv ? "selected" : ""}
              onClick={() => changeSpeed(lv)}
            >
              <Wind size={15} />
              {lv} 檔
            </button>
          ))}
        </div>
      </section>

      <section className="tv-section">
        <div className="tv-section-title">
          <div>
            <span className="tv-eyebrow">OSCILLATION & MODE</span>
            <h3>擺頭與風類模式</h3>
          </div>
          <span className="tv-current-input">{MODE_LABELS[mode]}</span>
        </div>

        <div className="tv-input-grid">
          <button
            type="button"
            disabled={busy}
            className={power && oscillate ? "selected" : ""}
            onClick={toggleOscillate}
          >
            <RefreshCw size={15} />
            {oscillate ? "擺頭：開" : "擺頭：關"}
          </button>
          {(["normal", "natural", "sleep"] as const).map((m) => (
            <button
              key={m}
              type="button"
              disabled={busy}
              className={power && mode === m ? "selected" : ""}
              onClick={() => changeMode(m)}
            >
              {MODE_LABELS[m]}
            </button>
          ))}
        </div>
      </section>

      <section className="tv-section">
        <div className="tv-section-title">
          <div>
            <span className="tv-eyebrow">AUTO-OFF TIMER</span>
            <h3>定時關機</h3>
          </div>
          <span className="tv-current-input">
            {timerMinutes > 0 ? `剩餘 ${timerMinutes} 分` : "未設定"}
          </span>
        </div>

        <div className="tv-input-grid">
          {[0, 30, 60, 120].map((mins) => (
            <button
              key={mins}
              type="button"
              disabled={!power || busy}
              className={power && timerMinutes === mins ? "selected" : ""}
              onClick={() => changeTimer(mins)}
            >
              <Clock size={14} />
              {mins === 0 ? "關閉定時" : `${mins} 分`}
            </button>
          ))}
        </div>
      </section>

      <section className="tv-agent">
        <div className="tv-agent-heading">
          <div className="tv-agent-icon">
            <Bot size={22} />
          </div>
          <div>
            <strong>Fan Agent</strong>
            <span>MAIN AGENT · MCP</span>
          </div>
          <span className="tv-agent-online">ONLINE</span>
        </div>

        <div className="tv-agent-message">
          <Bot size={17} />
          <p>{message}</p>
        </div>

        <form className="tv-agent-form" onSubmit={executeCommand}>
          <input
            value={command}
            disabled={busy}
            onChange={(event) => setCommand(event.target.value)}
            placeholder="輸入指令，例如：開 3 檔並開啟擺頭"
            aria-label="輸入電風扇指令"
          />
          <button type="submit" disabled={busy || !command.trim()} aria-label="送出指令">
            <Send size={18} />
          </button>
        </form>

        <div className="tv-quick-commands">
          {["開電風扇 3 檔", "開啟左右擺頭", "切換自然風", "關閉電風扇"].map(
            (item) => (
              <button
                type="button"
                key={item}
                disabled={busy}
                onClick={() => setCommand(item)}
              >
                {item}
              </button>
            ),
          )}
        </div>

        {history.length > 0 && (
          <div className="tv-history">
            <span>最近操作</span>
            {history.map((item, index) => (
              <p key={`${item}-${index}`}>{item}</p>
            ))}
          </div>
        )}

        <p className="tv-agent-note">
          手動操作透過持久化請求佇列由 FanController 寫入操作日誌；自然語言指令經由 Fan Agent（MCP）執行。
        </p>
      </section>

      <div className="tv-footer-note">
        <Fan size={14} />
        <span>DC Smart Stand Fan</span>
      </div>
    </div>
  );
}