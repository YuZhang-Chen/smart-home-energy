import TVControl from "./TVControl";
import CurtainControl from "./CurtainControl";
import FanControl from "./FanControl";
import RobotVacuumControl from "./RobotVacuumControl";
import { PlanForm, type Submit } from "./PlanForm";
import { useEffect, useState } from "react";
import {
  ArrowRight,
  CalendarClock,
  Check,
  ChevronDown,
  CircleHelp,
  Fan,
  MapPin,
  Power,
  Radio,
  ShieldCheck,
  TriangleAlert,
  Waves,
  Wind,
} from "lucide-react";
import {
  dateLabel,
  isFresh,
  labels,
  type DeviceSnapshot,
  type Home,
  type SceneDevice,
  type Task,
} from "../../types";

export { PlanForm };

const finite = (value: number | undefined, digits = 0) =>
  value === undefined || !Number.isFinite(value) ? "—" : value.toFixed(digits);

function TaskActions({
  task,
  snapshot,
  realNow,
  submit,
  busy,
}: {
  task: Task;
  snapshot: DeviceSnapshot;
  realNow: number;
  submit: Submit;
  busy: boolean;
}) {
  const [confirmStop, setConfirmStop] = useState(false);
  const [checked, setChecked] = useState(false);
  const plan = task.ac_plan ?? task.plan;
  const [maxCost, setMaxCost] = useState(plan?.cost ?? 0);
  const context = { task_id: task.task_id, expected_version: task.version };
  const state = snapshot.state;
  const canStop =
    isFresh(snapshot, realNow) &&
    state?.status === "running" &&
    state.task_id === task.task_id &&
    !!state.run_id &&
    state.run_id === task.run_id;
  return (
    <div className="task-actions">
      {task.status === "pending" && plan && (
        <>
          {task.device_id === "washer-1" && (
            <label>
              核准費用上限（NT$）
              <input
                aria-label="核准費用上限"
                type="number"
                min={plan.cost}
                step="any"
                required
                value={maxCost}
                disabled={busy}
                onChange={(e) => setMaxCost(e.target.valueAsNumber)}
              />
            </label>
          )}
          <button
            className="button primary wide"
            disabled={
              busy ||
              (task.device_id === "washer-1" &&
                (!Number.isFinite(maxCost) || maxCost < plan.cost))
            }
            onClick={() =>
              submit("approve", {
                ...context,
                ...(task.device_id === "washer-1" ? { max_cost: maxCost } : {}),
              })
            }
          >
            <Check size={16} />
            {task.device_id === "ac-1" ? "核准冷氣計畫" : "核准洗衣計畫"}
          </button>
        </>
      )}
      {["needs_details", "pending", "scheduled"].includes(task.status) && (
        <button
          className="button subtle wide"
          disabled={busy}
          onClick={() => submit("cancel", context)}
        >
          取消計畫
        </button>
      )}
      {["starting", "running", "unknown"].includes(task.status) &&
        (confirmStop ? (
          <div className="confirm-box">
            <p>確定現在停止嗎？這次任務不會自動重跑。</p>
            <div className="field-pair">
              <button
                className="button danger"
                disabled={busy || !canStop}
                onClick={() => submit("abort", { ...context, confirmed: true })}
              >
                確認停止
              </button>
              <button
                className="button subtle"
                onClick={() => setConfirmStop(false)}
              >
                繼續運轉
              </button>
            </div>
          </div>
        ) : (
          <button
            className="button subtle wide"
            disabled={busy || !canStop}
            onClick={() => setConfirmStop(true)}
          >
            <Power size={16} />
            {task.device_id === "ac-1" ? "關閉冷氣" : "停止洗衣"}
          </button>
        ))}
      {["failed", "unknown"].includes(task.status) && (
        <>
          <button
            className="button subtle wide"
            disabled={busy}
            onClick={() => submit("query", context)}
          >
            重新查核設備
          </button>
          <label className="check-label">
            <input
              type="checkbox"
              checked={checked}
              onChange={(e) => setChecked(e.target.checked)}
            />
            我已檢查設備，確認可以解除
          </label>
          <button
            className="button subtle wide"
            disabled={busy || !checked || !isFresh(snapshot, realNow)}
            onClick={() => submit("reset", { ...context, confirmed: true })}
          >
            解除異常
          </button>
        </>
      )}
    </div>
  );
}

function TaskCard({
  task,
  snapshot,
  realNow,
  submit,
  busy,
  active,
}: {
  task: Task;
  snapshot: DeviceSnapshot;
  realNow: number;
  submit: Submit;
  busy: boolean;
  active: boolean;
}) {
  const plan = task.ac_plan ?? task.plan;
  const matching =
    snapshot.state?.task_id === task.task_id &&
    !!task.run_id &&
    snapshot.state?.run_id === task.run_id;
  const state = matching ? snapshot.state : null;
  return (
    <section className="task-card" aria-label="設備計畫">
      <div className="task-heading">
        <span className="eyebrow">{active ? "CURRENT PLAN" : "LAST PLAN"}</span>
        <span
          className={`status-tag ${task.status === "running" ? "active" : ""}`}
        >
          {labels[task.status] ?? task.status}
        </span>
      </div>
      {plan && (
        <>
          <p className="plan-dates">
            {dateLabel(
              task.ac_plan ? task.ac_plan.constraints.start : task.plan!.start,
            )}
            <ArrowRight size={13} />
            {dateLabel(
              task.ac_plan ? task.ac_plan.constraints.end : task.plan!.end,
            )}
          </p>
          {task.ac_plan && (
            <p className="plan-detail">
              目標 {task.ac_plan.constraints.target_c}°C · 舒適{" "}
              {task.ac_plan.constraints.minimum_c}–
              {task.ac_plan.constraints.maximum_c}°C
            </p>
          )}
          <div className="quote-grid">
            <div>
              <span>預估用電</span>
              <strong>
                {plan.energy_kwh.toFixed(3)}
                <small> kWh</small>
              </strong>
            </div>
            <div>
              <span>預估費用</span>
              <strong>
                <small>NT$ </small>
                {plan.cost.toFixed(2)}
              </strong>
            </div>
          </div>
          <p className="fine-print">
            {plan.tariff.official ? "台電費率增量估算" : "模擬費率估算"}
            ，非實際帳單。{task.ac_plan && "費用超估會提醒，仍以舒適優先。"}
          </p>
        </>
      )}
      {state && (
        <div className="progress-area">
          <div>
            <span>{task.device_id === "ac-1" ? "時段進度" : state.stage}</span>
            <b>{Math.round(state.progress * 100)}%</b>
          </div>
          <progress aria-label="任務進度" max={1} value={state.progress} />
        </div>
      )}
      {task.message && <p className="task-message">{task.message}</p>}
      {active && (
        <TaskActions
          key={`${task.task_id}:${task.version}`}
          task={task}
          snapshot={snapshot}
          realNow={realNow}
          submit={submit}
          busy={busy}
        />
      )}
    </section>
  );
}

export default function DevicePanel({
  device,
  home,
  realNow,
  lightOn,
  setLightOn,
  tvPower,
  onTVPowerChange,
  submit,
  busy,
  connected,
  onRefresh,
}: {
  device: SceneDevice;
  home: Home | null;
  realNow: number;
    lightOn: boolean;
  setLightOn: (on: boolean) => void;

  tvPower: boolean;
  onTVPowerChange: (power: boolean) => void;

  submit: Submit;
  busy: boolean;
  connected: boolean;
  onRefresh?: () => void;
}) {
  const live =
    device.id === "ac-1" || device.id === "washer-1" ? device.id : null;
  const snapshot = live ? home?.devices[live] : undefined;
  const state = snapshot?.state,
    fresh = isFresh(snapshot, realNow);
  const task = snapshot?.active_task ?? snapshot?.latest_task;
  const [showEdit, setShowEdit] = useState(false);
  const bulbState = home?.devices["bulb-1"]?.state;
  const bulbFresh = isFresh(home?.devices["bulb-1"], realNow);
  const [brightness, setBrightness] = useState(100);
  const [kelvin, setKelvin] = useState(2700);
  useEffect(() => {
    if (bulbState) {
      setBrightness(Math.max(1, Math.round(bulbState.level * 100 / 254)));
      setKelvin(Math.round(1_000_000 / bulbState.mired / 100) * 100);
    }
  }, [bulbState?.state_version]);
  const canEdit =
    !snapshot?.active_task ||
    ["needs_details", "pending", "scheduled"].includes(
      snapshot.active_task.status,
    );
  return (
    <aside className="device-panel" aria-label="設備控制面板">
      <div className="panel-topline">
        <span className="eyebrow">DEVICE DETAILS</span>
        <span className="panel-number">
          {live || device.id === "bulb-1" || device.id === "curtain-1" || device.id === "tv-1" || device.id === "fan-1" || device.id === "fan-2" || device.id === "robot-vacuum-1"
            ? "已串接虛擬設備"
            : device.source === "local"
              ? "本頁互動"
              : "場景設備"}
        </span>
      </div>
      <div className="device-title">
        <div className="device-icon-large">
          {device.id === "ac-1" ? (
            <Wind size={30} strokeWidth={1.4} />
          ) : device.id === "washer-1" ? (
            <Waves size={30} strokeWidth={1.4} />
          ) : device.id === "fan-1" || device.id === "fan-2" ? (
            <Fan size={30} strokeWidth={1.4} />
          ) : (
            <Radio size={28} strokeWidth={1.4} />
          )}
        </div>
        <div>
          <h2>{device.name}</h2>
          <p>{device.english}</p>
        </div>
      </div>
      <p className="location">
        <MapPin size={13} />
        {device.location}
      </p>
      {live ? (
        <>
          <div
            className={`connection-strip ${fresh && connected ? "online" : "waiting"}`}
          >
            <span className="status-dot" />
            {!state
              ? "等待設備首次回報"
              : !fresh
                ? "設備回報已過期，保留最後數值"
                : !connected
                  ? "連線中斷，正在重新連線"
                  : (labels[state.status] ?? state.status)}
          </div>
          <div className="telemetry-grid">
            <div className="metric main-metric">
              <span>{live === "ac-1" ? "目前室溫" : "洗衣進度"}</span>
              <strong>
                {live === "ac-1"
                  ? finite(state?.temperature_c, 1)
                  : state
                    ? Math.round(state.progress * 100)
                    : "—"}
                <small>{live === "ac-1" ? "°C" : "%"}</small>
              </strong>
            </div>
            <div className="metric">
              <span>即時功率</span>
              <strong>
                {finite(state?.power_w)}
                <small> W</small>
              </strong>
            </div>
            <div className="metric">
              <span>本任務用電</span>
              <strong>
                {finite(state?.energy_kwh, 3)}
                <small> kWh</small>
              </strong>
            </div>
          </div>
          {state && (
            <p className="last-seen">
              最後回報 {dateLabel(state.observed_at)}（台北）
            </p>
          )}
          {task && snapshot && (
            <TaskCard
              task={task}
              snapshot={snapshot}
              realNow={realNow}
              submit={submit}
              busy={busy || !connected}
              active={!!snapshot.active_task}
            />
          )}
          {home && canEdit && (
            <>
              {snapshot?.active_task && (
                <button
                  className="edit-toggle"
                  aria-expanded={showEdit}
                  onClick={() => setShowEdit(!showEdit)}
                >
                  調整計畫條件
                  <ChevronDown size={16} />
                </button>
              )}
              {(!snapshot?.active_task || showEdit) && (
                <PlanForm
                  key={snapshot?.active_task?.task_id ?? `${device.id}:new`}
                  device={device}
                  home={home}
                  task={snapshot?.active_task ?? null}
                  submit={submit}
                  busy={busy || !connected}
                />
              )}
            </>
          )}
          {!home && (
            <div className="empty-note">
              <TriangleAlert size={19} />
              <p>請啟動本機控制服務。連線恢復後，設備資訊會自動出現。</p>
            </div>
          )}
          <div className="panel-footnote">
            <ShieldCheck size={16} />
            <p>
              計畫經你核准才會執行。關閉網頁後，已核准任務仍由本機服務管理。
            </p>
          </div>
        </>
      ) : device.id === "bulb-1" ? (
        <>
          <div className={`connection-strip ${bulbFresh && connected ? "online" : "waiting"}`}>
            <span className="status-dot" />
            {!bulbState ? "等待設備首次回報" : !bulbFresh || !connected
              ? "設備回報已過期，保留最後數值" : bulbState.transitioning
                ? "燈光調整中" : bulbState.fault ?? "設備狀態已同步"}
          </div>
          {home?.devices["bulb-1"]?.automation && (() => {
            const auto = home.devices["bulb-1"].automation!;
            const overrideClock = auto.override_until
              ? new Intl.DateTimeFormat("zh-TW", {
                  timeZone: "Asia/Taipei",
                  hour: "2-digit",
                  minute: "2-digit",
                  hour12: false,
                }).format(new Date(auto.override_until))
              : null;
            const summary = !auto.enabled
              ? "自動照明：已停用"
              : auto.reason === "manual_override"
                ? `自動照明：手動暫停至 ${overrideClock ?? "下一時段"}`
                : auto.reason === "day"
                  ? "自動照明：白天關燈"
                  : `自動照明：晚間 ${auto.brightness}% · ${auto.kelvin}K`;
            return (
              <div className="light-automation-strip">
                <span className={`status-tag ${auto.enabled && auto.reason !== "manual_override" ? "active" : ""}`}>
                  {summary}
                </span>
                {auto.enabled && auto.reason === "manual_override" && (
                  <button
                    type="button"
                    className="secondary-action"
                    disabled={busy || !connected}
                    onClick={() => submit("lighting_resume", { device_id: "bulb-1" })}
                  >
                    恢復自動
                  </button>
                )}
                {auto.last_error && <p className="fine-print">{auto.last_error}</p>}
              </div>
            );
          })()}
          <div className="light-preview" data-on={lightOn}>
            <div className="light-orb" />
            <span>
              {lightOn ? "讓日常，多一點溫暖。" : "留一點安靜，給此刻。"}
            </span>
          </div>
          <div className="telemetry-grid">
            <div className="metric">
              <span>即時功率</span>
              <strong>
                {finite(bulbState?.power_w, 1)}
                <small> W</small>
              </strong>
            </div>
            <div className="metric">
              <span>累計用電</span>
              <strong>
                {finite(bulbState?.energy_kwh, 3)}
                <small> kWh</small>
              </strong>
            </div>
          </div>
          <div className="light-control">
            <div>
              <h3>客廳照明</h3>
              <p>{lightOn ? `已開啟 · ${Math.round((bulbState?.level ?? 254) * 100 / 254)}% · ${Math.round(1_000_000 / (bulbState?.mired ?? 370))}K` : "已關閉 · 保留環境光"}</p>
            </div>
            <button
              className="switch"
              role="switch"
              aria-label="客廳燈泡"
              aria-checked={lightOn}
              disabled={busy || !connected || !bulbFresh}
              onClick={() => setLightOn(!lightOn)}
            >
              <span />
            </button>
          </div>
          <div className="light-settings">
            <label>亮度 {brightness}%
              <input type="range" aria-label="燈泡亮度" min="1" max="100" value={brightness}
                disabled={busy || !connected || !bulbFresh}
                onChange={(event) => setBrightness(Number(event.target.value))} />
            </label>
            <label>色溫 K
              <input type="number" aria-label="燈泡色溫" min="2700" max="6500" step="100" value={kelvin}
                disabled={busy || !connected || !bulbFresh}
                onChange={(event) => setKelvin(Number(event.target.value))} />
            </label>
            <button type="button" disabled={busy || !connected || !bulbFresh || kelvin < 2700 || kelvin > 6500}
              onClick={() => submit("set_bulb", { device_id: "bulb-1", power: true,
                brightness_percent: brightness, kelvin })}>
              套用照明設定
            </button>
          </div>
          <div className="panel-footnote">
            <CircleHelp size={16} />
            <p>照明效果依設備回報同步；關閉時保留上次亮度與色溫。</p>
          </div>
        </>
     ) : device.id === "tv-1" ? (
  <TVControl
    power={tvPower}
    onPowerChange={onTVPowerChange}
    tvState={home?.devices["tv-1"]?.state ?? null}
    submit={submit}
    busy={busy}
    onRefresh={onRefresh}
  />
) : device.id === "curtain-1" ? (
  <CurtainControl
    initialStatus={home?.devices["curtain-1"]?.state ?? null}
    initialSchedules={home?.devices["curtain-1"]?.schedules}
    submit={submit}
    busy={busy}
    onRefresh={onRefresh}
  />
) : device.id === "fan-1" || device.id === "fan-2" ? (
  <FanControl
    deviceId={device.id}
    fanState={home?.devices[device.id]?.state ?? null}
    submit={submit}
    busy={busy}
    onRefresh={onRefresh}
  />
) : device.id === "robot-vacuum-1" ? (
  <RobotVacuumControl
    state={home?.devices["robot-vacuum-1"]?.state ?? null}
    fresh={home?.devices["robot-vacuum-1"]?.fresh ?? false}
    busy={busy}
    onRefresh={onRefresh}
  />
) : (
  <div className="display-info">
          <Radio size={30} strokeWidth={1.3} />
          <h3>留給未來的智慧日常</h3>
          <p>
            這是客廳中的{device.name}
            。目前提供場景與位置資訊，尚未串接設備服務。
          </p>
          <span className="status-tag">資訊展示</span>
        </div>
      )}
    </aside>
  );
}
