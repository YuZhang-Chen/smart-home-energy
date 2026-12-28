import { lazy, memo, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowUpRight,
  Armchair,
  Bot,
  ChevronRight,
  CircleHelp,
  Lightbulb,
  Maximize,
  Fan,
  RotateCcw,
  SlidersHorizontal,
  Tv,
  WashingMachine,
  Wind,
  Blinds,
} from "lucide-react";
import {
  CopilotSidebar,
  useConfigureSuggestions,
  useRenderTool,
} from "@copilotkit/react-core/v2";
import { z } from "zod";
import { useCommands, useHome } from "./hooks/useHome";
import { useVoiceBridge } from "./hooks/useVoiceBridge";
import type { ResidentMode } from "./scene/ResidentAvatar";
import {
  CurtainActionCard,
  FanActionCard,
  LightActionCard,
  ProposalCard,
  RobotVacuumActionCard,
  TVActionCard,
  VoiceChatInput,
  submitVoiceMessageToChat,
} from "./components/assistant";
import DayNightControls from "./components/controls/DayNightControls";
import {
  calculateDayNight,
  clockWithMode,
  displayedMinute,
  localMinute,
  replaySimulation,
  setManualMinute,
  setPausedSimulationMinute,
  toggleSimulation,
  type DayNightState,
  type TimeMode,
} from "./utils/dayNight";
import DevicePanel from "./components/devices/DevicePanel";
import { DiagnosticsView, EnergyView, SettingsView } from "./pages";
import {
  devices,
  isFresh,
  labels,
  type DeviceId,
  type Home,
  type SceneDevice,
} from "./types";

const Scene = lazy(() => import("./scene/Scene"));
const icons = {
  "ac-1": Wind,
  "washer-1": WashingMachine,
  "bulb-1": Lightbulb,
  "tv-1": Tv,
  "curtain-1": Blinds,
  "fan-1": Fan,
  "fan-2": Fan,
  "robot-vacuum-1": Bot,
};

const MemoizedCopilotSidebar = memo(CopilotSidebar);

const COPILOT_LABELS = {
  modalHeaderTitle: "家庭助理",
  chatInputPlaceholder: "描述你想安排的設備需求…",
  chatInputToolbarStartTranscribeButtonLabel: "語音輸入",
  chatInputToolbarCancelTranscribeButtonLabel: "取消錄音",
  chatInputToolbarFinishTranscribeButtonLabel: "完成錄音並辨識",
};

export default function App() {
  const suggestionConfig = useMemo(
    () => ({
      consumerAgentId: "home",
      available: "before-first-message" as const,
      suggestions: [
        { title: "開冷氣", message: "幫我開冷氣一小時" },
        { title: "安排洗衣", message: "幫我安排洗衣" },
        { title: "調整燈光", message: "把客廳燈調到 40% 暖光" },
        { title: "打開電視", message: "幫我打開電視並切換到 HDMI 2" },
        { title: "拉開窗簾", message: "把客廳窗簾打開一半" },
        { title: "開電風扇", message: "幫我打開電風扇並調到 3 檔開啟擺頭" },
        { title: "掃地機器人", message: "幫我用強力模式啟動掃地機器人清掃" },
      ],
    }),
    [],
  );
  useConfigureSuggestions(suggestionConfig);
  const [selected, setSelected] = useState<DeviceId>("ac-1");
  const [tvPower, setTvPower] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [assistantOpen, setAssistantOpen] = useState(true);
  const [page, setPage] = useState<"room" | "energy" | "settings" | "diagnostics">("room");
  const opener = useRef<HTMLElement | null>(null);
  const drawer = useRef<HTMLDivElement>(null);
  const [reset, setReset] = useState(0);
  const [showHelp, setShowHelp] = useState(false);
  const [dayNight, setDayNight] = useState<DayNightState>(() => ({
    mode: "real",
    manualMinute: localMinute(new Date()),
    anchorMinute: localMinute(new Date()),
    anchorTime: performance.now(),
    playing: false,
  }));
  const minute = displayedMinute(dayNight);
  const lighting = calculateDayNight(minute);
  const { home, error, refresh, realNow } = useHome();
  const { submit, pending, notice } = useCommands(refresh);
  const [residentMode, setResidentMode] = useState<ResidentMode>("sit");
  const [voiceText, setVoiceText] = useState("");
  const sendVoiceToChat = useCallback((text: string) => {
    setAssistantOpen(true);
    return submitVoiceMessageToChat(text);
  }, []);
  const voice = useVoiceBridge(refresh, sendVoiceToChat);

  const curtainStatus = home?.devices["curtain-1"]?.state ?? null;
  useEffect(() => {
    const remoteTvPower = home?.devices["tv-1"]?.state?.power;
    if (typeof remoteTvPower === "boolean") {
      setTvPower(remoteTvPower);
    }
  }, [home?.devices["tv-1"]?.state?.power]);

  const renderContext = useRef<{
    home: Home | null;
    submit: (kind: string, payload: Record<string, unknown>) => void;
    busy: boolean;
  }>({ home, submit, busy: !!pending });
  renderContext.current = { home, submit, busy: !!pending };

  useRenderTool({
    name: "render_task_card",
    parameters: z.object({ task_id: z.string(), version: z.number(), device_id: z.string() }),
    render: ({ parameters }) => {
      const current = renderContext.current;
      return (
        <ProposalCard
          taskId={parameters.task_id}
          version={parameters.version}
          home={current.home}
          submit={current.submit}
          busy={current.busy}
        />
      );
    },
  }, []);
  useRenderTool({
    name: "render_light_card",
    parameters: z.object({ request_id: z.string() }),
    render: ({ parameters }) => parameters.request_id ? <LightActionCard requestId={parameters.request_id} /> : null,
  }, []);
  useRenderTool({
    name: "render_tv_card",
    parameters: z.object({
      device_id: z.string().optional(),
      request_id: z.string().optional(),
      summary: z.string().optional(),
    }),
    render: ({ parameters }) => (
      <TVActionCard
        requestId={parameters.request_id}
        summary={parameters.summary}
        home={renderContext.current.home}
      />
    ),
  }, []);
  useRenderTool({
    name: "render_curtain_card",
    parameters: z.object({
      device_id: z.string().optional(),
      request_id: z.string().optional(),
      summary: z.string().optional(),
    }),
    render: ({ parameters }) => (
      <CurtainActionCard
        requestId={parameters.request_id}
        summary={parameters.summary}
        home={renderContext.current.home}
      />
    ),
  }, []);
  useRenderTool({
    name: "render_fan_card",
    parameters: z.object({
      device_id: z.string().optional(),
      request_id: z.string().optional(),
      summary: z.string().optional(),
    }),
    render: ({ parameters }) => (
      <FanActionCard
        deviceId={parameters.device_id}
        requestId={parameters.request_id}
        summary={parameters.summary}
        home={renderContext.current.home}
      />
    ),
  }, []);
  useRenderTool({
    name: "render_robot_vacuum_card",
    parameters: z.object({
      device_id: z.string().optional(),
      request_id: z.string().optional(),
      summary: z.string().optional(),
    }),
    render: ({ parameters }) => (
      <RobotVacuumActionCard
        requestId={parameters.request_id}
        summary={parameters.summary}
        home={renderContext.current.home}
      />
    ),
  }, []);
  useEffect(() => {
    if (!drawerOpen) return;
    const previous = opener.current ?? (document.activeElement instanceof HTMLElement ? document.activeElement : null);
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") { setDrawerOpen(false); return; }
      if (event.key !== "Tab" || !drawer.current) return;
      const focusable = [...drawer.current.querySelectorAll<HTMLElement>('button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])')].filter(item => item.offsetParent !== null);
      if (!focusable.length) { event.preventDefault(); drawer.current.focus(); return; }
      const first = focusable[0], last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    };
    document.addEventListener("keydown", onKey);
    drawer.current?.querySelector<HTMLElement>("button, input, select, textarea")?.focus();
    return () => { document.removeEventListener("keydown", onKey); previous?.focus(); };
  }, [drawerOpen]);
  const bulb = home?.devices["bulb-1"];
  const lightOn = bulb?.state?.power ?? false;
  const lightLevel = lightOn ? (bulb?.state?.level ?? 254) / 254 : 0;
  const lightMired = bulb?.state?.mired ?? 370;
  const device = devices.find((d) => d.id === selected)!;
  const connectedCount = home
    ? (["ac-1", "washer-1", "bulb-1", "tv-1", "curtain-1", "fan-1", "fan-2", "robot-vacuum-1"] as const).filter((id) =>
        isFresh(home.devices[id], realNow),
      ).length
    : 0;
  const stateText = (item: SceneDevice) => {
    if (item.id === "bulb-1")
      return !bulb?.state ? "等待回報" : !isFresh(bulb, realNow)
        ? "回報過期" : lightOn ? "燈光已開啟" : "燈光已關閉";
    if (item.id === "curtain-1") {
      if (!curtainStatus) return "等待連線";

      const { position, target, status } = curtainStatus;

      if (status === "moving") {
        if (target > position + 0.5) return "開啟中";
        if (target < position - 0.5) return "關閉中";
      }

      if (position <= 1) return "全關";
      if (position >= 99) return "全開";

      return `半開 ${Math.round(position)}%`;
    }
    if (item.id === "tv-1") {
      const tv = home?.devices["tv-1"]?.state;
      if (!tv) return tvPower ? "運作中" : "待機中";
      if (!tv.power) return "待機中";
      const volText = tv.muted ? "靜音" : `${tv.volume}%`;
      const playText = tv.playback === "playing" ? " · 播放中" : tv.playback === "paused" ? " · 已暫停" : "";
      return `運作中 · ${tv.input} · ${volText}${playText}`;
    }
    if (item.id === "fan-1" || item.id === "fan-2") {
      const fanSnapshot = home?.devices[item.id];
      const fan = fanSnapshot?.state;
      if (!fan) return "等待連線";
      if (!isFresh(fanSnapshot, realNow)) return "回報過期";
      if (!fan.power) return "待機中";
      const oscText = fan.oscillate ? " · 擺頭" : "";
      return `運轉中 · ${fan.speed} 檔${oscText}`;
    }
    if (item.id === "robot-vacuum-1") {
      const rvSnapshot = home?.devices["robot-vacuum-1"];
      const rv = rvSnapshot?.state;
      if (!rv) return "等待連線";
      if (!isFresh(rvSnapshot, realNow)) return "回報過期";
      const map: Record<string, string> = { docked: "已停靠", charging: "充電中", cleaning: "清掃中", paused: "已暫停", returning: "回充中" };
      return `${map[rv.status] ?? rv.status} · 電量 ${Math.round(rv.battery)}%`;
    }
    if (item.id !== "ac-1" && item.id !== "washer-1") return "資訊展示";
    const snapshot = home?.devices[item.id];
    if (!snapshot?.state) return "等待連線";
    if (!isFresh(snapshot, realNow)) return "回報過期";
    return (
      labels[snapshot.active_task?.status ?? snapshot.state.status] ??
      "等待回報"
    );
  };
  const handleAssistantOpenChange = useCallback((open: boolean) => {
    setAssistantOpen(open);
    if (open) setDrawerOpen(false);
  }, []);
  const panelOpen = drawerOpen ? "left" : assistantOpen ? "right" : "none";
  return (
    <div className="app-shell" data-panel-open={panelOpen}>
      <header className="topbar">
        <a className="brand" href="/" aria-label="日常之間 首頁">
          <span className="brand-icon">
            <Armchair size={24} strokeWidth={1.6} />
          </span>
          <span>
            日常之間<small>SMART LIVING</small>
          </span>
        </a>
        <nav aria-label="主要導覽">
          {([ ["room", "我的客廳"], ["energy", "用電紀錄"], ["settings", "偏好設定"], ["diagnostics", "系統診斷"] ] as const).map(([key, label]) => <button key={key} className={page === key ? "nav-current" : "nav-button"} aria-current={page === key ? "page" : undefined} onClick={() => setPage(key)}>{label}{page === key && <span />}</button>)}
        </nav>
        <div className="local-status">
          <span
            className={`status-dot ${!error && connectedCount ? "" : "muted"}`}
          />
          本機智慧家庭
        </div>
      </header>
      <main>
        {notice && <div className={`request-notice ${notice.error ? "error" : ""}`} role={notice.error ? "alert" : "status"}>{notice.text}</div>}
        {page === "energy" ? <EnergyView /> : page === "settings" ? <SettingsView submit={submit} busy={!!pending} /> : page === "diagnostics" ? <DiagnosticsView /> : <>
        <section className="page-heading">
          <div>
            <div className="breadcrumb">
              我的家庭
              <ChevronRight size={12} />
              客廳
            </div>
            <h1>
              家的每一刻，<span>都在掌握。</span>
            </h1>
            <p>轉個角度，看看設備如何照顧你的日常。</p>
          </div>
          <div className="room-summary">
            <span>YOUR LIVING ROOM</span>
            <p>
              <b>08</b> 場景設備 <i /> <b>08</b> 控制設備
            </p>
          </div>
        </section>
        {error && (
          <div className="service-warning" role="status">
            {error}設備數值與動畫將依回報時間判定是否過期。
          </div>
        )}
        <div className="workspace">
          <div className="room-column">
            <section
              className="scene-card"
              aria-label="3D 智慧客廳"
              style={{
                background: `radial-gradient(ellipse at 50% 52%, ${lighting.sky} 0%, color-mix(in srgb, ${lighting.sky} 88%, white) 58%, color-mix(in srgb, ${lighting.sky} 78%, white) 100%)`,
              }}
            >
              <div className="scene-topbar">
                <div>
                  <span className="status-dot" />
                  <b>客廳</b>
                  <span className="scene-subtitle">LIVING ROOM / 01</span>
                </div>
                <span className="view-badge">45° 等角視圖</span>
              </div>
              <div className="scene-canvas">
                <Suspense
                  fallback={
                    <div className="scene-fallback">正在準備你的客廳…</div>
                  }
                >
                  <Scene
                    selected={selected}
                    onSelect={(id) => { setSelected(id); setAssistantOpen(false); setDrawerOpen(true); }}
                    lightOn={lightOn}
                    lightLevel={lightLevel}
                    lightMired={lightMired}
                    dayNight={dayNight}
                    home={home}
                    realNow={realNow}
                    reset={reset}
                    residentMode={residentMode}
                    onToggleResidentMode={() => setResidentMode((m) => (m === "sit" ? "roam" : "sit"))}
                    isSpeaking={voice.isSpeaking}
                    residentSpeech={voice.residentSpeech}
                    speakerState={voice.speakerState}
                    speakerReply={voice.speakerReply}
                    onSpeakerClick={() => (voice.isRecording ? voice.stopMic() : voice.startMic())}
                  />
                </Suspense>
              </div>
              <div className="scene-actions">
                <span className="scene-caption">
                  <span />
                  LOW-POLY HOME
                </span>
                <div>
                  <button
                    aria-label="操作說明"
                    aria-expanded={showHelp}
                    title="操作說明"
                    onClick={() => setShowHelp(!showHelp)}
                  >
                    <CircleHelp size={17} />
                  </button>
                  <button
                    aria-label="重設視角"
                    title="重設視角"
                    onClick={() => setReset((value) => value + 1)}
                  >
                    <RotateCcw size={17} />
                  </button>
                </div>
              </div>
              {showHelp && (
                <div className="scene-help" role="status">
                  <b>用你的角度，探索客廳</b>
                  <p>
                    按住拖曳：旋轉視角
                    <br />
                    滑動滾輪／雙指縮放：拉近拉遠
                    <br />
                    點擊家電或下方清單：查看設備
                    <br />
                    重設視角：回到 45° 俯視
                  </p>
                </div>
              )}
            </section>
            <div className="scene-bottom-note">
              <span>
                <Maximize size={13} />
                拖曳旋轉・滾輪縮放・點擊設備
              </span>
              <span>你的客廳，你的視角</span>
            </div>
            <div
              style={{
                display: "flex",
                flexWrap: "wrap",
                gap: "8px",
                alignItems: "center",
                padding: "10px 14px",
                marginTop: "10px",
                borderRadius: "16px",
                background: "#faf7f0",
                border: "1px solid #e2dccf",
                fontFamily: "inherit",
              }}
            >
              <button
                type="button"
                onClick={() => setResidentMode((m) => (m === "sit" ? "roam" : "sit"))}
                style={{
                  padding: "7px 14px",
                  borderRadius: "999px",
                  border: "1px solid #d4cec0",
                  background: "#f2ede2",
                  color: "#343e39",
                  fontSize: "13px",
                  fontWeight: 500,
                  cursor: "pointer",
                  fontFamily: "inherit",
                }}
              >
                {residentMode === "sit" ? "讓小人起來走動" : "讓小人坐回沙發"}
              </button>
              <button
                type="button"
                onClick={() => (voice.isRecording ? voice.stopMic() : voice.startMic())}
                disabled={voice.busy && !voice.isRecording}
                style={{
                  padding: "7px 14px",
                  borderRadius: "999px",
                  border: voice.isRecording ? "1px solid #c96a5d" : "1px solid #c8d2c2",
                  background: voice.isRecording ? "#fdf0ee" : "#ebf0e8",
                  color: voice.isRecording ? "#a33c2e" : "#3a4f38",
                  fontSize: "13px",
                  fontWeight: 500,
                  cursor: "pointer",
                  fontFamily: "inherit",
                }}
              >
                {voice.isRecording ? "停止收音並傳送" : "對音箱說話（麥克風）"}
              </button>
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  if (!voiceText.trim() || voice.busy) return;
                  voice.speakAndSend(voiceText);
                  setVoiceText("");
                }}
                style={{ display: "flex", gap: "8px", flex: 1, minWidth: "240px" }}
              >
                <input
                  value={voiceText}
                  onChange={(e) => setVoiceText(e.target.value)}
                  placeholder="輸入台詞讓小人說給音箱（例：幫我把客廳燈打開）"
                  style={{
                    flex: 1,
                    padding: "7px 14px",
                    borderRadius: "999px",
                    border: "1px solid #dad3c5",
                    background: "#ffffff",
                    color: "#343e39",
                    fontSize: "13px",
                    outline: "none",
                    fontFamily: "inherit",
                  }}
                />
                <button
                  type="submit"
                  disabled={voice.busy}
                  style={{
                    padding: "7px 16px",
                    borderRadius: "999px",
                    border: "none",
                    background: "#586f54",
                    color: "#ffffff",
                    fontSize: "13px",
                    fontWeight: 500,
                    cursor: voice.busy ? "wait" : "pointer",
                    fontFamily: "inherit",
                    opacity: voice.busy ? 0.65 : 1,
                  }}
                >
                  {voice.speakerState === "processing" ? "傳送中…" : "讓小人說"}
                </button>
              </form>
              {voice.errorText && (
                <span style={{ color: "#b9382c", fontSize: "12px", width: "100%" }}>
                  {voice.errorText}
                </span>
              )}
            </div>
            <DayNightControls
              mode={dayNight.mode}
              minute={minute}
              playing={dayNight.playing}
              onMode={(mode: TimeMode) =>
                setDayNight((current) =>
                  clockWithMode(current, mode, Date.now(), performance.now()),
                )
              }
              onMinute={(value) =>
                setDayNight((current) =>
                  current.mode === "simulation"
                    ? setPausedSimulationMinute(current, value)
                    : setManualMinute(current, value),
                )
              }
              onToggle={() =>
                setDayNight((current) => toggleSimulation(current, performance.now()))
              }
              onReplay={() =>
                setDayNight((current) => replaySimulation(current, performance.now()))
              }
            />
            <section className="device-list-section" aria-label="客廳設備清單">
              <div className="list-heading">
                <h2>
                  <SlidersHorizontal size={16} />
                  客廳設備 <span>8</span>
                </h2>
                <span>{connectedCount} / 8 台服務回報中</span>
              </div>
              <div className="device-list">
                {devices.map((item) => {
                  const Icon = icons[item.id];
                  return (
                    <button
                      key={item.id}
                      className={`device-chip ${selected === item.id ? "selected" : ""}`}
                      aria-pressed={selected === item.id}
                      onClick={(event) => { opener.current = event.currentTarget; setSelected(item.id); setAssistantOpen(false); setDrawerOpen(true); }}
                    >
                      <Icon size={21} strokeWidth={1.6} />
                      <span>
                        <b>{item.name}</b>
                        <small>{stateText(item)}</small>
                      </span>
                      <ChevronRight size={14} />
                    </button>
                  );
                })}
              </div>
            </section>
            <div className="room-tip">
              <Lightbulb size={17} />
              <p>試著開關智慧燈泡，為客廳換一種氛圍。</p>
              <button onClick={(event) => { opener.current = event.currentTarget; setSelected("bulb-1"); setAssistantOpen(false); setDrawerOpen(true); }}>
                試試看
                <ArrowUpRight size={13} />
              </button>
            </div>
          </div>
        </div>
        {drawerOpen && <div className="drawer-scrim" onMouseDown={(event) => { if (event.target === event.currentTarget) setDrawerOpen(false); }}><div ref={drawer} className="device-drawer" role="dialog" aria-modal="true" aria-label={`${device.name}設備控制`}><div className="drawer-heading"><b>{device.name}設備控制</b><button onClick={() => setDrawerOpen(false)} aria-label="關閉設備控制">×</button></div><DevicePanel key={selected} device={device} home={home} realNow={realNow} lightOn={lightOn} setLightOn={(on) => submit("set_bulb", { device_id: "bulb-1", power: on })} tvPower={tvPower} onTVPowerChange={setTvPower} submit={submit} busy={!!pending} connected={!!home && !error} onRefresh={refresh} /></div></div>}
        </>}
      </main>
      <footer>
        <span>
          日常之間 <i /> 讓科技，安靜地融入生活。
        </span>
        <span>設備排程：Asia/Taipei <i /> 晝夜：本機／展示時間</span>
      </footer>
      <MemoizedCopilotSidebar
        agentId="home"
        threadId="home"
        open={assistantOpen}
        onOpenChange={handleAssistantOpenChange}
        width="25vw"
        labels={COPILOT_LABELS}
        input={VoiceChatInput}
      />
    </div>
  );
}

export {
  CurtainActionCard,
  FanActionCard,
  LightActionCard,
  ProposalCard,
  RobotVacuumActionCard,
  TVActionCard,
};