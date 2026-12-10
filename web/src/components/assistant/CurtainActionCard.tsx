import type { Home } from "../../types";
import { DEFAULT_ACTION_STATUS_LABELS, useRequestStatus } from "./useRequestStatus";

const STATUS_LABELS: Record<string, string> = {
  ...DEFAULT_ACTION_STATUS_LABELS,
  dispatched: "正在移動窗簾",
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
  const { data, offline, actionStatus } = useRequestStatus(requestId);
  const snap = home?.devices["curtain-1"];
  const curtain = snap?.state ?? null;
  const schedulesCount = snap?.schedules?.filter((s) => s.enabled).length ?? 0;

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
