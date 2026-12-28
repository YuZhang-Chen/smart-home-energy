import { useCallback, useRef, useState } from "react";
import { convertAudioBlobToWav } from "../utils/audioWav";

export type SpeakerState = "idle" | "listening" | "processing" | "replying" | "error";

export interface VoiceBridge {
  speakerState: SpeakerState;
  isRecording: boolean;
  isSpeaking: boolean;
  residentSpeech: string;
  speakerReply: string;
  errorText: string;
  startMic: () => Promise<void>;
  stopMic: () => void;
  speakAndSend: (text: string) => Promise<void>;
}

function speakTTS(text: string, pitch = 1.05, rate = 1.05): Promise<void> {
  return new Promise((resolve) => {
    if (typeof window === "undefined" || !("speechSynthesis" in window)) {
      setTimeout(resolve, Math.min(2400, Math.max(900, text.length * 140)));
      return;
    }
    window.speechSynthesis.cancel();
    const utter = new SpeechSynthesisUtterance(text);
    utter.lang = "zh-TW";
    utter.pitch = pitch;
    utter.rate = rate;
    let settled = false;
        const done = () => { if (!settled) { settled = true; clearTimeout(timer); resolve(); } };
        const timer = window.setTimeout(done, 6000);
        utter.onend = done;
        utter.onerror = done;
    utter.onerror = () => resolve();
    window.speechSynthesis.speak(utter);
  });
}

async function sendToHomeAgent(text: string): Promise<string> {
  const id = `voice_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
  const response = await fetch("/api/assistant/ag-ui", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
    },
    body: JSON.stringify({
      threadId: "home",
      runId: id,
      state: {},
      messages: [{ id: `msg_${id}`, role: "user", content: text }],
      tools: [],
      context: [],
      forwardedProps: {},
    }),
  });

  if (!response.ok) {
    const errBody = await response.text().catch(() => "");
    throw new Error(errBody || `系統回傳錯誤 (${response.status})`);
  }

  const raw = await response.text();
  let reply = "";
  for (const line of raw.split("\n")) {
    if (!line.startsWith("data:")) continue;
    const payload = line.slice(5).trim();
    if (!payload) continue;
    try {
      const evt = JSON.parse(payload);
      if (evt.type === "TEXT_MESSAGE_CONTENT" && typeof evt.delta === "string") {
        reply += evt.delta;
      }
    } catch {
      // 忽略非 JSON 事件行
    }
  }
  return reply.trim() || "已為您送出指令給家庭系統。";
}

export function useVoiceBridge(onSystemUpdated?: () => void): VoiceBridge {
  const [speakerState, setSpeakerState] = useState<SpeakerState>("idle");
  const [isRecording, setIsRecording] = useState(false);
  const [isSpeaking, setIsSpeaking] = useState(false);
  const [residentSpeech, setResidentSpeech] = useState("");
  const [speakerReply, setSpeakerReply] = useState("");
  const [errorText, setErrorText] = useState("");

  const recorderRef = useRef<MediaRecorder | null>(null);
  const micStartingRef = useRef(false);
  const busyRef = useRef(false);
  const chunksRef = useRef<Blob[]>([]);

  const dispatchCommand = useCallback(
    async (text: string) => {
      const clean = text.trim();
      if (!clean) {
        setSpeakerState("idle");
        return;
      }
      setSpeakerState("processing");
      setErrorText("");
      try {
        const reply = await sendToHomeAgent(clean);
        setSpeakerReply(reply);
        setSpeakerState("replying");
        onSystemUpdated?.();
        await speakTTS(reply.slice(0, 80), 0.92, 1.08);
        setSpeakerState("idle");
      } catch (err) {
        setErrorText(err instanceof Error ? err.message : "傳送指令失敗");
        setSpeakerState("error");
        setTimeout(() => setSpeakerState("idle"), 3500);
      }
    },
    [onSystemUpdated],
  );

  // 模式 A：讓小人唸出台詞 → 聲波傳給音箱 → 送交系統
  const speakAndSend = useCallback(
    async (text: string) => {
      const clean = text.trim();
      if (!clean) return;
      setErrorText("");
      setResidentSpeech(clean);
      setIsSpeaking(true);
      setSpeakerState("listening");
      await speakTTS(clean, 1.12, 1.02);
      setIsSpeaking(false);
      await dispatchCommand(clean);
    },
    [dispatchCommand],
  );

  // 模式 B：真實麥克風收音 → Whisper ASR (/api/asr/transcribe) → 送交系統
  const startMic = useCallback(async () => {
    if (micStartingRef.current || recorderRef.current?.state === "recording") return;
    micStartingRef.current = true;
    if (isRecording) return;
    setErrorText("");
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      micStartingRef.current = false;
      const recorder = new MediaRecorder(stream);
      chunksRef.current = [];
      recorder.ondataavailable = (e) => {
        if (e.data.size > 0) chunksRef.current.push(e.data);
      };
      recorder.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        setIsRecording(false);
        setIsSpeaking(false);
        setSpeakerState("processing");
        try {
          const blob = new Blob(chunksRef.current, { type: recorder.mimeType || "audio/webm" });
          const wav = await convertAudioBlobToWav(blob);
          const res = await fetch("/api/asr/transcribe", {
            method: "POST",
            headers: {
              "Content-Type": "audio/wav",
              "x-audio-filename": "voice.wav",
            },
            body: await wav.arrayBuffer(),
          });
          const data = await res.json();
          if (!res.ok) throw new Error(data.detail || "語音辨識失敗");
          const recognized = String(data.text || "").trim();
          if (!recognized) throw new Error("沒有偵測到語音內容");
          setResidentSpeech(recognized);
          await dispatchCommand(recognized);
        } catch (err) {
          setErrorText(err instanceof Error ? err.message : "語音辨識錯誤");
          setSpeakerState("error");
          setTimeout(() => setSpeakerState("idle"), 3500);
        }
      };
      recorderRef.current = recorder;
      recorder.start();
      setIsRecording(true);
      setIsSpeaking(true);
      setResidentSpeech("正在聆聽你說話…");
      setSpeakerState("listening");
    } catch {
      setErrorText("無法開啟麥克風，請確認瀏覽器權限");
      setSpeakerState("error");
      setTimeout(() => setSpeakerState("idle"), 3500);
    }
  }, [dispatchCommand, isRecording]);

  const stopMic = useCallback(() => {
    if (recorderRef.current && recorderRef.current.state !== "inactive") {
      recorderRef.current.stop();
    }
  }, []);

  return {
    speakerState,
    isRecording,
    isSpeaking,
    residentSpeech,
    speakerReply,
    errorText,
    startMic,
    stopMic,
    speakAndSend,
  };
}