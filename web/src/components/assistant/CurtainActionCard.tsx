import type { Home } from "../../types";

export function CurtainActionCard({
  summary,
  home,
}: {
  summary?: string;
  home: Home | null;
}) {
  const snap = home?.devices["curtain-1"];
  const curtain = snap?.state ?? null;
  const schedulesCount = snap?.schedules?.filter((s) => s.enabled).length ?? 0;
  return (
    <div className="proposal-card" aria-live="polite">
      <strong>客廳窗簾</strong>
      <p>
        {curtain
          ? `目前 ${Math.round(curtain.position)}%（目標 ${Math.round(curtain.target)}%）${schedulesCount > 0 ? ` · 啟用排程 ${schedulesCount} 筆` : ""}`
          : "已套用設定"}
      </p>
      {summary && <p>{summary}</p>}
    </div>
  );
}
