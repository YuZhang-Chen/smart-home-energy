import { useMemo } from "react";
import { useResource } from "./useResource";

interface DeviceUsage {
  device_id: string;
  power_w: number;
  today_kwh: number;
  today_cost: number | null;
  month_kwh: number;
  month_cost: number | null;
}

interface EnergyData {
  incremental_cost: number | null;
  total_power_w?: number;
  devices?: DeviceUsage[];
  tasks: {
    task_id: string;
    device_id: string;
    status: string;
    plan?: { energy_kwh: number; cost: number } | null;
    ac_plan?: { energy_kwh: number; cost: number } | null;
  }[];
  samples: { device_id: string; observed_at: string; power_w?: number }[];
}

const DEVICE_NAMES: Record<string, string> = {
  "ac-1": "冷氣",
  "washer-1": "洗衣機",
  "bulb-1": "智慧燈泡",
  "tv-1": "電視",
  "curtain-1": "窗簾",
};

const finite = (value: number | null | undefined, digits = 0) =>
  value == null || !Number.isFinite(value) ? "—" : value.toFixed(digits);

export function EnergyView() {
  const { value, error } = useResource<EnergyData>("/api/energy");

  const { points, bucketCount } = useMemo(() => {
    const samples = value?.samples ?? [];
    if (samples.length === 0) return { points: "", bucketCount: 0 };
    const sorted = [...samples]
      .filter((s) => Number.isFinite(Date.parse(s.observed_at)))
      .sort((a, b) => Date.parse(a.observed_at) - Date.parse(b.observed_at));
    const latestByDevice = new Map<string, number>();
    const bucketTotals = new Map<number, number>();
    for (const s of sorted) {
      const power = Number(s.power_w ?? 0);
      latestByDevice.set(s.device_id, Number.isFinite(power) ? power : 0);
      const bucket = Math.floor(Date.parse(s.observed_at) / 1000);
      let total = 0;
      for (const p of latestByDevice.values()) total += p;
      bucketTotals.set(bucket, total);
    }
    const series = Array.from(bucketTotals.entries())
      .sort((a, b) => a[0] - b[0])
      .map(([, total]) => total)
      .slice(-180);
    const max = Math.max(1, ...series);
    const poly = series
      .map(
        (total, i, arr) =>
          `${arr.length < 2 ? 0 : (i / (arr.length - 1)) * 100},${100 - (total / max) * 88}`,
      )
      .join(" ");
    return { points: poly, bucketCount: series.length };
  }, [value]);

  const deviceList = value?.devices ?? [];
  const totalPower =
    value?.total_power_w ??
    deviceList.reduce((sum, item) => sum + Number(item.power_w ?? 0), 0);

  return (
    <section className="system-view">
      <div className="breadcrumb">家庭管理　›　用電紀錄</div>
      <h1>用電紀錄</h1>
      <p className="system-intro">
        查看全屋設備即時功率、累計用電與家庭增量費用估算。
      </p>
      {error && <div className="service-warning">{error}</div>}
      <div className="system-cards">
        <article className="system-card energy-total">
          <span>家庭增量費用</span>
          <strong>{value && value.incremental_cost != null && Number.isFinite(value.incremental_cost) ? `NT$ ${value.incremental_cost.toFixed(2)}` : "—"}</strong>
          <small>
            含已核准設備任務與本月設備回報用電 · 全屋即時 {finite(totalPower, 1)} W
          </small>
        </article>
        <article className="system-card">
          <span>全屋總功率趨勢</span>
          <div className="chart-wrap">
            <svg
              viewBox="0 0 100 100"
              preserveAspectRatio="none"
              aria-label="全屋總功率趨勢"
            >
              <polyline
                points={points}
                fill="none"
                stroke="#668f75"
                strokeWidth="1.7"
                vectorEffect="non-scaling-stroke"
              />
            </svg>
          </div>
          {deviceList.length > 0 && (
            <small>
              {deviceList
                .map(
                  (d) =>
                    `${DEVICE_NAMES[d.device_id] ?? d.device_id} ${finite(d.power_w, 1)} W`,
                )
                .join(" · ")}
            </small>
          )}
          <small>
            {bucketCount} 個時間點（依 {value?.samples.length ?? 0} 筆回報樣本加總）
          </small>
        </article>
      </div>

      <h2>各設備用電</h2>
      <div className="system-table">
        <div
          className="table-head"
          style={{ gridTemplateColumns: "1.2fr 1fr 1fr 1fr 1fr" }}
        >
          <span>設備</span>
          <span>即時功率</span>
          <span>今日用電</span>
          <span>本月用電</span>
          <span>本月費用</span>
        </div>
        {deviceList.map((d) => (
          <div
            className="table-row"
            key={d.device_id}
            style={{ gridTemplateColumns: "1.2fr 1fr 1fr 1fr 1fr" }}
          >
            <span>{DEVICE_NAMES[d.device_id] ?? d.device_id}</span>
            <span>{finite(d.power_w, 1)} W</span>
            <span>{finite(d.today_kwh, 3)} kWh</span>
            <span>{finite(d.month_kwh, 3)} kWh</span>
            <span>{d.month_cost != null && Number.isFinite(d.month_cost) ? `NT$ ${d.month_cost.toFixed(2)}` : "—"}</span>
          </div>
        ))}
      </div>

      <h2>近期設備任務</h2>
      <div className="system-table">
        <div className="table-head">
          <span>設備</span>
          <span>狀態</span>
          <span>預估用電</span>
          <span>預估費用</span>
        </div>
        {(value?.tasks ?? []).slice(0, 20).map((t) => {
          const p = t.ac_plan ?? t.plan;
          return (
            <div className="table-row" key={t.task_id}>
              <span>{DEVICE_NAMES[t.device_id] ?? t.device_id}</span>
              <span>{t.status}</span>
              <span>{p ? `${p.energy_kwh.toFixed(3)} kWh` : "—"}</span>
              <span>{p ? `NT$ ${p.cost.toFixed(2)}` : "—"}</span>
            </div>
          );
        })}
      </div>
    </section>
  );
}
