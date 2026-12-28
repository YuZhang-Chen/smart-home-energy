import { useMemo } from "react";
import { useResource } from "./useResource";

interface EnergyDeviceItem {
  device_id: string;
  name: string;
  category: "scheduled" | "realtime";
  fresh: boolean;
  status_text: string;
  power_w: number;
  power_source: "measured" | "estimated";
  today_kwh: number;
  today_cost: number | null;
  month_kwh: number;
  month_cost: number | null;
  share_percent: number;
}

interface EnergyTaskItem {
  task_id: string;
  device_id: string;
  status: string;
  plan?: { energy_kwh: number; cost: number } | null;
  ac_plan?: { energy_kwh: number; cost: number } | null;
}

interface EnergyResponse {
  incremental_cost: number | null;
  total_power_w?: number;
  tasks: EnergyTaskItem[];
  samples: { device_id: string; observed_at: string; power_w?: number }[];
  tariff_info?: {
    plan: string;
    plan_label: string;
    official: boolean;
  };
  summary?: {
    total_power_w: number;
    active_devices: number;
    total_devices: number;
    telemetry_kwh: number;
    telemetry_cost: number | null;
    warning: string | null;
  };
  devices?: EnergyDeviceItem[];
  power_series?: { at: string; power_w: number }[];
}

const DEVICE_NAMES: Record<string, string> = {
  "ac-1": "冷氣",
  "washer-1": "洗衣機",
  "bulb-1": "智慧燈泡",
  "tv-1": "智慧電視",
  "curtain-1": "智慧窗簾",
  "fan-1": "1號電風扇",
  "fan-2": "2號電風扇",
  "robot-vacuum-1": "掃地機器人",
};

const formatCost = (value: number | null | undefined): string =>
  value != null && Number.isFinite(value) ? `NT$ ${value.toFixed(2)}` : "—";

export function EnergyView() {
  const { value, error } = useResource<EnergyResponse>("/api/energy");

  const series = value?.power_series ?? [];
  const points = useMemo(() => {
    if (series.length > 0) {
      const max = Math.max(10, ...series.map((s) => s.power_w));
      return series
        .map(
          (s, i, arr) =>
            `${arr.length < 2 ? 0 : (i / (arr.length - 1)) * 100},${100 - (s.power_w / max) * 86}`,
        )
        .join(" ");
    }
    const samples = value?.samples ?? [];
    const max = Math.max(1, ...samples.map((s) => Number(s.power_w ?? 0)));
    return samples
      .slice(-180)
      .map(
        (s, i, arr) =>
          `${arr.length < 2 ? 0 : (i / (arr.length - 1)) * 100},${100 - (Number(s.power_w ?? 0) / max) * 88}`,
      )
      .join(" ");
  }, [series, value?.samples]);

  const devices = value?.devices ?? [];
  const summary = value?.summary;
  const tariffInfo = value?.tariff_info;

  const topDevice = useMemo(() => {
    if (devices.length === 0) return null;
    return [...devices].sort(
      (a, b) => (b.month_kwh ?? 0) - (a.month_kwh ?? 0) || b.power_w - a.power_w,
    )[0];
  }, [devices]);

  const peakPower = useMemo(() => {
    if (series.length === 0) return 0;
    return Math.max(...series.map((s) => s.power_w));
  }, [series]);

  return (
    <section className="system-view">
      <div className="breadcrumb">家庭管理 › 用電紀錄</div>
      <div className="energy-header-row">
        <div>
          <h1>用電紀錄與電費整合</h1>
          <p className="system-intro">
            整合全屋 7 台設備的即時功率、本月計量用電與家庭增量電費估算。
          </p>
        </div>
        {tariffInfo && (
          <span className={`energy-plan-badge ${tariffInfo.official ? "is-official" : ""}`}>
            {tariffInfo.official ? "台電正式費率 · " : ""}{tariffInfo.plan_label}
          </span>
        )}
      </div>

      {error && <div className="service-warning">{error}</div>}
      {summary?.warning && <div className="service-warning">{summary.warning}</div>}

      <div className="energy-kpi-grid">
        <article className="system-card energy-kpi">
          <span>全屋即時總功率</span>
          <strong>
            {Number(summary?.total_power_w ?? value?.total_power_w ?? 0).toFixed(1)} <small>W</small>
          </strong>
          <small>
            {summary?.active_devices ?? 0} / {summary?.total_devices ?? 7} 台設備耗電中
          </small>
        </article>

        <article className="system-card energy-kpi energy-total">
          <span>本月累計用電與電費</span>
          <strong>{formatCost(summary?.telemetry_cost)}</strong>
          <small>
            累計 {Number(summary?.telemetry_kwh ?? 0).toFixed(4)} kWh（全屋 7 台設備）
          </small>
        </article>

        <article className="system-card energy-kpi">
          <span>家庭增量費用估算</span>
          <strong>{formatCost(value?.incremental_cost)}</strong>
          <small>含已核准排程與本月設備計量（非實際帳單）</small>
        </article>

        <article className="system-card energy-kpi">
          <span>主要耗電設備</span>
          <strong>
            {topDevice && ((topDevice.month_kwh ?? 0) > 0 || topDevice.power_w > 0)
              ? (topDevice.name ?? DEVICE_NAMES[topDevice.device_id] ?? topDevice.device_id)
              : "尚無耗電"}
          </strong>
          <small>
            {topDevice && ((topDevice.month_kwh ?? 0) > 0 || topDevice.power_w > 0)
              ? `即時 ${Number(topDevice.power_w ?? 0).toFixed(1)} W · 占比 ${Number(topDevice.share_percent ?? 0).toFixed(1)}%`
              : "開啟任一設備後將自動統計"}
          </small>
        </article>
      </div>

      <h2>全屋 7 台設備耗電明細</h2>
      <div className="energy-device-grid">
        {devices.map((dev) => (
          <article className={`energy-device-card ${dev.power_w > 0 ? "is-active" : ""}`} key={dev.device_id}>
            <div className="energy-device-top">
              <div>
                <strong>{dev.name ?? DEVICE_NAMES[dev.device_id] ?? dev.device_id}</strong>
                <span className="energy-device-status">
                  {dev.status_text ?? ""}
                </span>
              </div>
            </div>

            <div className="energy-device-metrics">
              <div>
                <span>即時功率</span>
                <b>{Number(dev.power_w ?? 0).toFixed(1)} W</b>
              </div>
              <div>
                <span>本月用電</span>
                <b>{(dev.month_kwh ?? 0).toFixed(4)} kWh</b>
              </div>
              <div>
                <span>本月電費</span>
                <b>{formatCost(dev.month_cost)}</b>
              </div>
            </div>

            <div className="energy-share-row">
              <div className="energy-share-track">
                <div
                  className="energy-share-fill"
                  style={{ width: `${Math.min(100, Math.max(0, Number(dev.share_percent ?? 0)))}%` }}
                />
              </div>
              <span>{Number(dev.share_percent ?? 0).toFixed(1)}%</span>
            </div>
          </article>
        ))}
      </div>

      <h2>全屋功率趨勢</h2>
      <article className="system-card energy-chart-card">
        <div className="energy-chart-head">
          <span>最近 {series.length || value?.samples.length || 0} 筆全屋合計功率曲線</span>
          <small>區間峰值：{peakPower.toFixed(1)} W</small>
        </div>
        <div className="chart-wrap">
          <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-label="全屋功率趨勢">
            <polyline
              points={points}
              fill="none"
              stroke="#668f75"
              strokeWidth="1.8"
              vectorEffect="non-scaling-stroke"
            />
          </svg>
        </div>
      </article>

      <h2>近期排程設備任務（冷氣／洗衣機）</h2>
      <div className="system-table">
        <div className="table-head">
          <span>設備</span>
          <span>狀態</span>
          <span>預估用電</span>
          <span>預估費用</span>
        </div>
        {(value?.tasks ?? []).length === 0 ? (
          <div className="table-row">
            <span>尚無排程任務</span>
            <span>—</span>
            <span>—</span>
            <span>—</span>
          </div>
        ) : (
          (value?.tasks ?? []).slice(0, 20).map((t) => {
            const p = t.ac_plan ?? t.plan;
            return (
              <div className="table-row" key={t.task_id}>
                <span>{DEVICE_NAMES[t.device_id] ?? t.device_id}</span>
                <span>{t.status}</span>
                <span>{p ? `${p.energy_kwh.toFixed(3)} kWh` : "—"}</span>
                <span>{p ? `NT$ ${p.cost.toFixed(2)}` : "—"}</span>
              </div>
            );
          })
        )}
      </div>
    </section>
  );
}
