import { useCallback, useEffect, useRef, useState } from "react";
import { convertAudioBlobToWav } from "../utils/audioWav";

export type SpeakerState = "idle" | "listening" | "processing" | "replying" | "error";

export interface VoiceBridge {
  speakerState: SpeakerState;
  /** 朗讀指令、錄音或等待後端時為 true，此時不接受新操作。 */
  busy: boolean;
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
    // 沒有可用語音時瀏覽器可能不觸發任何事件，逾時後照常往下執行
    const timer = window.setTimeout(resolve, 6000);
    utter.onend = utter.onerror = () => {
      window.clearTimeout(timer);
      resolve();
    };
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

export function useVoiceBridge(
  onSystemUpdated?: () => void,
  onSendToChat?: (text: string) => boolean,
): VoiceBridge {
  const [speakerState, setSpeakerState] = useState<SpeakerState>("idle");
  const [isRecording, setIsRecording] = useState(false);
  const [isSpeaking, setIsSpeaking] = useState(false);
  const [residentSpeech, setResidentSpeech] = useState("");
  const [speakerReply, setSpeakerReply] = useState("");
  const [errorText, setErrorText] = useState("");

  const [busy, setBusy] = useState(false);

  const recorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  // 朗讀、錄音與送出共用一把鎖；op 編號讓已結束的流程不會改到新流程的狀態
  const busyRef = useRef(false);
  const opRef = useRef(0);

  const begin = useCallback((): number | null => {
    if (busyRef.current) return null;
    busyRef.current = true;
    setBusy(true);
    setErrorText("");
    // 中斷仍在朗讀的回覆，避免被麥克風錄進去
    window.speechSynthesis?.cancel();
    return ++opRef.current;
  }, []);

  const release = useCallback((op: number) => {
    if (op !== opRef.current) return;
    busyRef.current = false;
    setBusy(false);
  }, []);

  const fail = useCallback(
    (op: number, message: string) => {
      if (op !== opRef.current) return;
      release(op);
      setIsSpeaking(false);
      setErrorText(message);
      setSpeakerState("error");
      setTimeout(() => {
        if (op === opRef.current) setSpeakerState("idle");
      }, 3500);
    },
    [release],
  );

  // 卸載時作廢進行中的流程並關閉麥克風
  useEffect(
    () => () => {
      opRef.current += 1;
      busyRef.current = false;
      recorderRef.current?.stream.getTracks().forEach((t) => t.stop());
    },
    [],
  );

  const dispatchCommand = useCallback(
    async (op: number, text: string) => {
      setSpeakerState("processing");
      if (onSendToChat?.(text)) {
        if (op !== opRef.current) return;
        setSpeakerReply("已送交家庭助理，請於右側面板查看或確認");
        setSpeakerState("replying");
        release(op);
        onSystemUpdated?.();
        setTimeout(() => {
          onSystemUpdated?.();
          if (op === opRef.current) setSpeakerState("idle");
        }, 2500);
        return;
      }
      const reply = await sendToHomeAgent(text);
      if (op !== opRef.current) return;
      setSpeakerReply(reply);
      setSpeakerState("replying");
      release(op);
      onSystemUpdated?.();
      await speakTTS(reply.slice(0, 80), 0.92, 1.08);
      if (op === opRef.current) setSpeakerState("idle");
    },
    [onSendToChat, onSystemUpdated, release],
  );

  // 模式 A：讓小人唸出台詞 → 聲波傳給音箱 → 送交系統
  const speakAndSend = useCallback(
    async (text: string) => {
      const clean = text.trim();
      if (!clean) return;
      const op = begin();
      if (op === null) return;
      try {
        setResidentSpeech(clean);
        setIsSpeaking(true);
        setSpeakerState("listening");
        await speakTTS(clean, 1.12, 1.02);
        if (op !== opRef.current) return;
        setIsSpeaking(false);
        await dispatchCommand(op, clean);
      } catch (err) {
        fail(op, err instanceof Error ? err.message : "傳送指令失敗");
      }
    },
    [begin, dispatchCommand, fail],
  );

  // 模式 B：真實麥克風收音 → Whisper ASR (/api/asr/transcribe) → 送交系統
  const startMic = useCallback(async () => {
    const op = begin();
    if (op === null) return;
    let stream: MediaStream | undefined;
    const closeStream = () => stream?.getTracks().forEach((t) => t.stop());
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (op !== opRef.current) return closeStream();
      const recorder = new MediaRecorder(stream);
      chunksRef.current = [];
      recorder.ondataavailable = (e) => {
        if (e.data.size > 0) chunksRef.current.push(e.data);
      };
      recorder.onstop = async () => {
        closeStream();
        if (op !== opRef.current) return;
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
          await dispatchCommand(op, recognized);
        } catch (err) {
          fail(op, err instanceof Error ? err.message : "語音辨識錯誤");
        }
      };
      recorderRef.current = recorder;
      recorder.start();
      setIsRecording(true);
      setIsSpeaking(true);
      setResidentSpeech("正在聆聽你說話…");
      setSpeakerState("listening");
    } catch {
      closeStream();
      fail(op, "無法開啟麥克風，請確認瀏覽器權限");
    }
  }, [begin, dispatchCommand, fail]);

  const stopMic = useCallback(() => {
    if (recorderRef.current && recorderRef.current.state !== "inactive") {
      recorderRef.current.stop();
    }
  }, []);

  return {
    speakerState,
    busy,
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