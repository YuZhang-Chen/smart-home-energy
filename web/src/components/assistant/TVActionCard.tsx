import { useEffect, useState } from "react";
import { json } from "../../services/api";
import type { Home } from "../../types";

const STATUS_LABELS: Record<string, string> = {
  queued: "等待處理",
  dispatched: "已送出指令",
  accepted: "等待設備確認",
  confirmed: "設備已確認",
  rejected: "設備拒絕",
  unknown: "結果未知",
  superseded: "已被新指令取代",
};

export function TVActionCard({
  requestId,
  summary,
  home,
}: {
  requestId?: string;
  summary?: string;
  home: Home | null;
}) {
  const [data, setData] = useState<{
    status: string;
    result: string | null;
    action?: { status: string } | null;
  } | null>(null);
  const [offline, setOffline] = useState(false);

  useEffect(() => {
    if (!requestId) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const result = await json<NonNullable<typeof data>>(
          `/api/requests/${encodeURIComponent(requestId)}`,
        );
        if (!stopped) {
          setData(result);
          setOffline(false);
        }
        if (result.status !== "pending") return;
      } catch {
        if (!stopped) setOffline(true);
      }
      if (!stopped) timer = setTimeout(poll, 2000);
    };
    void poll();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [requestId]);

  const tv = home?.devices["tv-1"]?.state ?? null;
  const power = tv?.power ?? false;
  const muted = tv?.muted ?? false;
  const playLabel =
    tv?.playback === "playing"
      ? "播放中"
      : tv?.playback === "paused"
        ? "已暫停"
        : "已停止";
  const actionStatus =
    data?.action?.status ??
    (data?.status === "error"
      ? "rejected"
      : data?.status === "done"
        ? "confirmed"
        : "queued");

  return (
    <div className="proposal-card" aria-live="polite">
      <strong>客廳電視</strong>
      {requestId && (
        <p>
          {offline
            ? "無法連線，正在重新查詢"
            : STATUS_LABELS[actionStatus] ?? "處理中"}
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
