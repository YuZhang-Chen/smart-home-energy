import { useEffect, useState } from "react";
import { useLighting } from "../hooks/useHome";
import { dateLabel } from "../types";
import { useResource } from "./useResource";

type Props = { submit: (kind: string, payload: Record<string, unknown>) => void; busy: boolean };
type Settings = { preferences: Record<string, number>; tariff: { plan: string; baseline_kwh: Record<string, number> }; tariff_plans: Record<string, string>; tariff_source: Record<string, string>; clock: { speed: number }; active_tasks: unknown[] };

const minutesToTime = (total: number) =>
  `${Math.floor(total / 60).toString().padStart(2, "0")}:${(total % 60).toString().padStart(2, "0")}`;
const timeToMinutes = (value: string) =>
  Number(value.slice(0, 2)) * 60 + Number(value.slice(3, 5));
const timeOnlyLabel = (iso: string) =>
  new Intl.DateTimeFormat("zh-TW", { timeZone: "Asia/Taipei", hour: "2-digit", minute: "2-digit", hour12: false }).format(new Date(iso));

function lightingReasonLabel(reason: string, overrideUntil: string | null, lastError: string | null): string {
  if (lastError) return `套用失敗（${lastError}）`;
  if (reason === "disabled") return "停用";
  if (reason === "day") return "白天關燈";
  if (reason === "night") return "晚間照明";
  if (reason === "manual_override") {
    return overrideUntil ? `手動暫停至 ${timeOnlyLabel(overrideUntil)}` : "手動暫停中";
  }
  return reason;
}

export function SettingsView({ submit, busy }: Props) {
  const { value, error } = useResource<Settings>("/api/settings");
  const { lighting, error: lightingError } = useLighting();
  const [prefs, setPrefs] = useState<Record<string, number>>({}), [plan, setPlan] = useState("simulated"), [baseline, setBaseline] = useState<Record<string, string>>({}), [baselineMonth, setBaselineMonth] = useState(() => new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Taipei", year: "numeric", month: "2-digit" }).format(new Date())), [baselineValue, setBaselineValue] = useState(""), [speed, setSpeed] = useState(1);
  const [initialized, setInitialized] = useState(false);
  const [lightEnabled, setLightEnabled] = useState(false);
  const [dayStart, setDayStart] = useState("06:00");
  const [nightStart, setNightStart] = useState("18:00");
  const [lightBrightness, setLightBrightness] = useState(40);
  const [lightKelvin, setLightKelvin] = useState(2700);
  const [lightVersion, setLightVersion] = useState<number | null>(null);
  useEffect(() => { if (!value || initialized) return; setPrefs(value.preferences); setPlan(value.tariff.plan); setBaseline(Object.fromEntries(Object.entries(value.tariff.baseline_kwh).map(([month, amount]) => [month, String(amount)]))); setSpeed(value.clock.speed); setInitialized(true); }, [value, initialized]);
  useEffect(() => {
    if (!lighting || lighting.rule.version === lightVersion) return;
    setLightEnabled(lighting.rule.enabled);
    setDayStart(minutesToTime(lighting.rule.day_start));
    setNightStart(minutesToTime(lighting.rule.night_start));
    setLightBrightness(lighting.rule.brightness);
    setLightKelvin(lighting.rule.kelvin);
    setLightVersion(lighting.rule.version);
  }, [lighting, lightVersion]);
  const pref = (key: string, label: string, min: number, max: number, step = 1) => <label className="setting-field" key={key}>{label}<input type="number" min={min} max={max} step={step} value={prefs[key] ?? ""} onChange={e => setPrefs(current => ({ ...current, [key]: Number(e.target.value) }))} /></label>;
  const lightingInvalid = dayStart === nightStart;
  return <section className="system-view"><div className="breadcrumb">家庭管理　›　偏好與進階設定</div><h1>偏好與設定</h1><p className="system-intro">調整助理採用的預設條件與費率資料。設定更新會交由本機控制服務保存。</p>{error && <div className="service-warning">{error}</div>}{value && <><article className="system-card settings-card"><h2>自動照明</h2><p>依時段自動控制客廳燈泡（bulb-1）：白天自動關燈，晚間套用指定亮度與色溫。手動操作燈泡會暫停自動規則至下一個時段邊界。</p>{lightingError && <div className="service-warning">{lightingError}</div>}{lighting && <><p className="fine-print">目前時段：{lighting.status.window === "day" ? "白天" : "晚間"} · 狀態：{lightingReasonLabel(lighting.status.reason, lighting.status.override_until, lighting.status.last_error)}{lighting.status.next_boundary ? ` · 下一次切換：${dateLabel(lighting.status.next_boundary)}（台北）` : ""}</p><label className="check-label"><input type="checkbox" aria-label="啟用自動照明" checked={lightEnabled} onChange={e => setLightEnabled(e.target.checked)} />啟用日夜自動照明</label><div className="settings-grid"><label className="setting-field">白天開始時間<input type="time" aria-label="白天開始時間" value={dayStart} onChange={e => setDayStart(e.target.value)} /></label><label className="setting-field">晚間開始時間<input type="time" aria-label="晚間開始時間" value={nightStart} onChange={e => setNightStart(e.target.value)} /></label><label className="setting-field">晚間亮度（{lightBrightness}%）<input type="range" aria-label="自動照明亮度" min="1" max="100" value={lightBrightness} onChange={e => setLightBrightness(Number(e.target.value))} /></label><label className="setting-field">晚間色溫（{lightKelvin}K）<input type="range" aria-label="自動照明色溫" min="2700" max="6500" step="100" value={lightKelvin} onChange={e => setLightKelvin(Number(e.target.value))} /></label></div>{lightingInvalid && <p className="service-warning">白天與晚間開始時間不能相同。</p>}<button className="primary-action" disabled={busy || lightingInvalid} onClick={() => submit("lighting_rule", { device_id: "bulb-1", expected_version: lighting.rule.version, enabled: lightEnabled, day_start: timeToMinutes(dayStart), night_start: timeToMinutes(nightStart), brightness: lightBrightness, kelvin: lightKelvin, presence_enabled: false })}>儲存自動照明</button>{lighting.status.reason === "manual_override" && <button type="button" className="secondary-action" disabled={busy} onClick={() => submit("lighting_resume", { device_id: "bulb-1" })}>恢復自動</button>}</>}</article><article className="system-card settings-card"><h2>助理常用偏好</h2><div className="settings-grid">{pref("target_c", "冷氣目標溫度（°C）", 16, 30, .5)}{pref("minimum_c", "舒適範圍下限（°C）", 16, 30, .5)}{pref("maximum_c", "舒適範圍上限（°C）", 16, 30, .5)}{pref("duration_minutes", "冷氣運轉時間（分鐘）", 15, 1440)}{pref("washer_hours", "洗衣完成期限（小時）", 1, 24)}{pref("quiet_start", "安靜時段開始（午夜後分鐘）", 0, 1439)}{pref("quiet_end", "安靜時段結束（午夜後分鐘）", 0, 1439)}</div><button className="primary-action" disabled={busy} onClick={() => submit("assistant_preferences", prefs)}>儲存偏好</button></article><article className="system-card settings-card"><h2>費率與每月基準</h2><label className="setting-field">費率方案<select value={plan} onChange={e => setPlan(e.target.value)}>{Object.entries(value.tariff_plans).map(([id, name]) => <option value={id} key={id}>{name}</option>)}</select></label><div className="baseline-list">{Object.entries(baseline).sort(([a], [b]) => a.localeCompare(b)).map(([month, amount]) => <label className="baseline-row" key={month}><span>{month}</span><input aria-label={`${month}基準用電`} type="number" min="0" step="0.1" value={amount} onChange={e => setBaseline(current => ({ ...current, [month]: e.target.value }))} /><span>kWh</span><button type="button" aria-label={`刪除 ${month} 基準`} onClick={() => setBaseline(current => Object.fromEntries(Object.entries(current).filter(([key]) => key !== month)))}>移除</button></label>)}</div><div className="baseline-add"><label className="setting-field">月份<input aria-label="新增基準月份" type="month" value={baselineMonth} onChange={e => setBaselineMonth(e.target.value)} /></label><label className="setting-field">基準用電（kWh）<input aria-label="新增基準用電" type="number" min="0" step="0.1" value={baselineValue} onChange={e => setBaselineValue(e.target.value)} /></label><button type="button" className="secondary-action" onClick={() => { if (baselineMonth && baselineValue !== "") setBaseline(current => ({ ...current, [baselineMonth]: baselineValue })); }}>新增月份</button></div><p className="fine-print">資料來源：{value.tariff_source.source_url} · 更新時間：{value.tariff_source.retrieved_at || "內建資料"}</p><button className="primary-action" disabled={busy} onClick={() => submit("tariff_settings", { plan, baseline_kwh: Object.fromEntries(Object.entries(baseline).filter(([, amount]) => amount !== "").map(([month, amount]) => [month, Number(amount)])) })}>儲存費率設定</button><button disabled={busy} className="secondary-action" onClick={() => submit("refresh_tariff_source", {})}>更新台電費率來源</button></article><article className="system-card settings-card"><h2>展示時鐘</h2><p>有未完成任務時無法切換時鐘倍率。</p><label className="setting-field">時間倍率<select value={speed} onChange={e => setSpeed(Number(e.target.value))}>{[0.1, 1, 2, 10, 60, 100].map(n => <option key={n} value={n}>{n}×</option>)}</select></label><button className="primary-action" disabled={busy || value.active_tasks.length > 0} onClick={() => submit("clock", { speed })}>套用時鐘</button></article></>}</section>;
}
