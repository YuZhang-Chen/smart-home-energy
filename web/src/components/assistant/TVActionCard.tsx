import type { Home } from "../../types";

export function TVActionCard({
  summary,
  home,
}: {
  summary?: string;
  home: Home | null;
}) {
  const tv = home?.devices["tv-1"]?.state ?? null;
  const power = tv?.power ?? false;
  const muted = tv?.muted ?? false;
  const playLabel = tv?.playback === "playing" ? "播放中" : tv?.playback === "paused" ? "已暫停" : "已停止";
  return (
    <div className="proposal-card" aria-live="polite">
      <strong>客廳電視</strong>
      <p>
        {tv
          ? power
            ? `運作中 · ${tv.input} · ${muted ? "靜音" : `音量 ${tv.volume}%`} · ${playLabel}`
            : "待機中"
          : "已套用設定"}
      </p>
      {summary && <p>{summary}</p>}
    </div>
  );
}
