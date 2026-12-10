import type { Home } from "../../types";
import { DEFAULT_ACTION_STATUS_LABELS, useRequestStatus } from "./useRequestStatus";

const RV_STATUS_LABELS: Record<string, string> = {
  docked: "已停靠",
  charging: "充電中",
  cleaning: "清掃中",
  paused: "已暫停",
  returning: "回充中",
};

const RV_MODE_LABELS: Record<string, string> = {
  quiet: "安靜模式",
  standard: "標準模式",
  strong: "強力模式",
};

export function RobotVacuumActionCard({
  requestId,
  summary,
  home,
}: {
  requestId?: string;
  summary?: string;
  home: Home | null;
}) {
  const { data, offline, actionStatus } = useRequestStatus(requestId);
  const rv = home?.devices["robot-vacuum-1"]?.state ?? null;

  return (
    <div className="proposal-card" aria-live="polite">
      <strong>掃地機器人</strong>
      {requestId && (
        <p>
          {offline
            ? "無法連線，正在重新查詢"
            : DEFAULT_ACTION_STATUS_LABELS[actionStatus] ?? "處理中"}
        </p>
      )}
      <p>
        {rv
          ? `${RV_STATUS_LABELS[rv.status] ?? rv.status} · ${RV_MODE_LABELS[rv.mode] ?? rv.mode} · 電量 ${Math.round(rv.battery)}% · 進度 ${Math.round(rv.progress)}%`
          : "等待設備狀態回報"}
      </p>
      {data?.result ? <p>{data.result}</p> : summary ? <p>{summary}</p> : null}
    </div>
  );
}
