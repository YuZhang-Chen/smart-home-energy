/** 讓 3D 語音指令走側邊聊天室送出，並等到該次執行結束才回報回覆或錯誤。 */

type VoiceSubmit = (text: string) => Promise<string>;

type ChatMessage = { id: string; role: string; content?: unknown };
type RunErrors = {
  onRunFailed: (params: { error: Error }) => void;
  onRunErrorEvent: (params: { event: { message?: string } }) => void;
};
export interface ChatAgent {
  messages: ChatMessage[];
  subscribe: (subscriber: RunErrors) => { unsubscribe: () => void };
}

const READY_TIMEOUT_MS = 10_000;
let activeSubmit: VoiceSubmit | null = null;
const waiting = new Set<(submit: VoiceSubmit) => void>();

/** 聊天輸入框可送出時登記；回傳取消登記的函式。 */
export function registerVoiceSubmit(submit: VoiceSubmit): () => void {
  activeSubmit = submit;
  for (const resolve of [...waiting]) resolve(submit);
  return () => {
    if (activeSubmit === submit) activeSubmit = null;
  };
}

function waitForChat(): Promise<VoiceSubmit> {
  return new Promise((resolve, reject) => {
    const onReady = (submit: VoiceSubmit) => {
      clearTimeout(timer);
      waiting.delete(onReady);
      resolve(submit);
    };
    const timer = setTimeout(() => {
      waiting.delete(onReady);
      reject(new Error("家庭助理尚未連線，指令沒有送出，請稍後再試"));
    }, READY_TIMEOUT_MS);
    waiting.add(onReady);
  });
}

export async function submitVoiceMessageToChat(text: string): Promise<string> {
  const submit = activeSubmit ?? (await waitForChat());
  return submit(text.trim());
}

function readableError(message: string | undefined): string {
  const status = message?.match(/HTTP (\d+)/)?.[1];
  if (!status) return message || "家庭助理工作未完成";
  const detail = message?.match(/"detail"\s*:\s*"([^"]+)"/)?.[1];
  return detail ?? `家庭助理暫時無法處理指令（HTTP ${status}）`;
}

/**
 * CopilotKit 的送出函式會吞掉錯誤，且可能先排在其他執行之後，
 * 因此以「這次新增的使用者訊息」為界，判斷是否送出、哪個錯誤與回覆屬於這次指令。
 */
export async function submitAndAwaitReply(
  agent: ChatAgent,
  submit: (text: string) => void | Promise<void>,
  text: string,
): Promise<string> {
  const known = new Set(agent.messages.map((message) => message.id));
  const ownIndex = () =>
    agent.messages
      .map((message) => message.role === "user" && message.content === text && !known.has(message.id))
      .lastIndexOf(true);
  let failure: string | null = null;
  const onError = (message: string | undefined) => {
    if (failure === null && ownIndex() >= 0) failure = readableError(message);
  };
  const subscription = agent.subscribe({
    onRunFailed: ({ error }) => onError(error.message),
    onRunErrorEvent: ({ event }) => onError(event.message),
  });
  try {
    await submit(text);
  } finally {
    subscription.unsubscribe();
  }
  const own = ownIndex();
  if (own < 0) throw new Error("家庭助理未連線，指令沒有送出，請稍後再試");
  if (failure !== null) throw new Error(failure);
  const reply = agent.messages
    .slice(own + 1)
    .filter((message) => message.role === "assistant" && typeof message.content === "string")
    .map((message) => String(message.content).trim())
    .filter(Boolean)
    .pop();
  return reply ?? "指令已送出，請查看家庭助理";
}
