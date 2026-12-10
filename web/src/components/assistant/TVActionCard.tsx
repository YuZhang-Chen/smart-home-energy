import type { Home } from "../../types";
import { DEFAULT_ACTION_STATUS_LABELS, useRequestStatus } from "./useRequestStatus";

export function TVActionCard({
  requestId,
  summary,
  home,
}: {
  requestId?: string;
  summary?: string;
  home: Home | null;
}) {
  const { data, offline, actionStatus } = useRequestStatus(requestId);
  const tv = home?.devices["tv-1"]?.state ?? null;
  const power = tv?.power ?? false;
  const muted = tv?.muted ?? false;
  const playLabel =
    tv?.playback === "playing"
      ? "播放中"
      : tv?.playback === "paused"
        ? "已暫停"
        : "已停止";

  return (
    <div className="proposal-card" aria-live="polite">
      <strong>客廳電視</strong>
      {requestId && (
        <p>
          {offline
            ? "無法連線，正在重新查詢"
            : DEFAULT_ACTION_STATUS_LABELS[actionStatus] ?? "處理中"}
        </p>
      )}
      <p>
        {tv
          ? power
            ? `運作中 · ${tv.input} · ${muted ? "靜音" : `音量 ${tv.volume}%`} · ${playLabel}`
            : "待機中"
          : "等待設備狀態回報"}
      </p>
      {data?.result ? <p>{data.result}</p> : summary ? <p>{summary}</p> : null}
    </div>
  );
}
