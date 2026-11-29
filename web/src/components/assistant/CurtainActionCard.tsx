import { useEffect, useState } from "react";
import { json } from "../../services/api";
import type { Home } from "../../types";

const STATUS_LABELS: Record<string, string> = {
  queued: "等待處理",
  dispatched: "正在移動窗簾",
  accepted: "等待設備確認",
  confirmed: "設備已確認",
  rejected: "設備拒絕",
  unknown: "結果未知",
  superseded: "已被新指令取代",
};

export function CurtainActionCard({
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

  const snap = home?.devices["curtain-1"];
  const curtain = snap?.state ?? null;
  const schedulesCount = snap?.schedules?.filter((s) => s.enabled).length ?? 0;
  const actionStatus =
    data?.action?.status ??
    (data?.status === "error"
      ? "rejected"
      : data?.status === "done"
        ? "confirmed"
        : "queued");

  return (
    <div className="proposal-card" aria-live="polite">
      <strong>客廳窗簾</strong>
      {requestId && (
        <p>
          {offline
            ? "無法連線，正在重新查詢"
            : STATUS_LABELS[actionStatus] ?? "處理中"}
        </p>
      )}
      <p>
        {curtain
          ? `目前 ${Math.round(curtain.position)}%（目標 ${Math.round(curtain.target)}%）${schedulesCount > 0 ? ` · 啟用排程 ${schedulesCount} 筆` : ""}`
          : "等待設備狀態回報"}
      </p>
      {data?.result ? <p>{data.result}</p> : summary ? <p>{summary}</p> : null}
    </div>
  );
}
