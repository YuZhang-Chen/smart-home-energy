import type { Home } from "../../types";
import { DEFAULT_ACTION_STATUS_LABELS, useRequestStatus } from "./useRequestStatus";

const FAN_MODE_LABELS: Record<string, string> = {
  normal: "一般風",
  natural: "自然風",
  sleep: "睡眠風",
};

export function FanActionCard({
  deviceId = "fan-1",
  requestId,
  summary,
  home,
}: {
  deviceId?: string;
  requestId?: string;
  summary?: string;
  home: Home | null;
}) {
  const { data, offline, actionStatus } = useRequestStatus(requestId);
  const fid = deviceId === "fan-2" ? "fan-2" : "fan-1";
  const fan = home?.devices[fid]?.state ?? null;
  const power = fan?.power ?? false;
  const modeLabel = fan ? FAN_MODE_LABELS[fan.mode] ?? fan.mode : "";

  return (
    <div className="proposal-card" aria-live="polite">
      <strong>客廳電風扇</strong>
      {requestId && (
        <p>
          {offline
            ? "無法連線，正在重新查詢"
            : DEFAULT_ACTION_STATUS_LABELS[actionStatus] ?? "處理中"}
        </p>
      )}
      <p>
        {fan
          ? power
            ? `開啟 · ${fan.speed} 檔 · ${modeLabel} · ${fan.oscillate ? "擺頭" : "固定"} · ${Math.round(fan.power_w)}W`
            : `關閉 · ${Math.round(fan.power_w)}W`
          : "等待設備狀態回報"}
      </p>
      {data?.result ? <p>{data.result}</p> : summary ? <p>{summary}</p> : null}
    </div>
  );
}
