import { act, render } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { VoiceChatInput } from "./VoiceChatInput";
import { submitVoiceMessageToChat, type ChatAgent } from "./voiceSubmit";

type Message = ChatAgent["messages"][number];
type Subscriber = Parameters<ChatAgent["subscribe"]>[0];
const { agent, subscribers } = vi.hoisted(() => {
  const subscribers = new Set<unknown>();
  return {
    subscribers,
    agent: {
      messages: [] as unknown[],
      subscribe: (subscriber: unknown) => {
        subscribers.add(subscriber);
        return { unsubscribe: () => subscribers.delete(subscriber) };
      },
    },
  };
});
vi.mock("@copilotkit/react-core/v2", () => ({
  CopilotChatInput: ({ value }: { value?: string }) => <output>{value}</output>,
  useAgent: () => ({ agent }),
}));

let id = 0;
const add = (role: string, content: string) => (agent.messages as Message[]).push({ id: `m${++id}`, role, content });
const emitFailure = (message: string) =>
  (subscribers as Set<Subscriber>).forEach((s) => s.onRunFailed({ error: new Error(message) }));

/** 模擬 CopilotChat：送出時先清空輸入框，再執行 run。 */
function Chat({ run, ready = true, draft = "" }: { run: (text: string, setValue: (v: string) => void) => Promise<void>; ready?: boolean; draft?: string }) {
  const [value, setValue] = useState(draft);
  const submit = (text: string) => {
    setValue("");
    return run(text, setValue);
  };
  return <VoiceChatInput value={value} onChange={setValue} onSubmitMessage={ready ? submit : undefined} />;
}

beforeEach(() => {
  agent.messages.length = 0;
  subscribers.clear();
});
afterEach(() => vi.useRealTimers());

it("waits for the run and returns only this command's reply", async () => {
  add("user", "開燈");
  add("assistant", "舊的回覆");
  render(<Chat run={async (text) => { add("user", text); await Promise.resolve(); add("assistant", ""); add("assistant", "新的回覆"); }} />);
  await expect(act(() => submitVoiceMessageToChat(" 開燈 "))).resolves.toBe("新的回覆");
  expect(subscribers.size).toBe(0);
});

it("reports run failures, but not failures of an earlier queued run", async () => {
  render(<Chat run={async (text) => {
    emitFailure("上一筆失敗");
    add("user", text);
    if (text === "開燈") emitFailure("HTTP 503: down");
    if (text === "關燈") emitFailure('HTTP 409: {"detail":"正在處理上一筆需求"}');
    add("assistant", "完成");
  }} />);
  await expect(act(() => submitVoiceMessageToChat("開燈"))).rejects.toThrow("家庭助理暫時無法處理指令（HTTP 503）");
  await expect(act(() => submitVoiceMessageToChat("關燈"))).rejects.toThrow("正在處理上一筆需求");
  await expect(act(() => submitVoiceMessageToChat("開窗簾"))).resolves.toBe("完成");
});

it("reports a command the chat refused and keeps the user's draft", async () => {
  const view = render(<Chat draft="草稿" run={async (text, setValue) => { await Promise.resolve(); setValue(text); }} />);
  await act(() => expect(submitVoiceMessageToChat("開燈")).rejects.toThrow("指令沒有送出"));
  expect(view.container).toHaveTextContent("草稿");
});

it("keeps the user's draft when a command succeeds", async () => {
  const view = render(<Chat draft="草稿" run={async (text) => { add("user", text); add("assistant", "好"); }} />);
  await act(() => submitVoiceMessageToChat("開燈"));
  expect(view.container).toHaveTextContent("草稿");
});

it("waits for the chat to become ready, and gives up after a timeout", async () => {
  vi.useFakeTimers();
  const run = vi.fn(async (text: string) => { add("user", text); add("assistant", "好"); });
  const view = render(<Chat run={run} ready={false} />);
  const first = submitVoiceMessageToChat("開燈");
  await act(async () => view.rerender(<Chat run={run} />));
  await expect(act(() => first)).resolves.toBe("好");

  view.rerender(<Chat run={run} ready={false} />);
  const second = expect(submitVoiceMessageToChat("關燈")).rejects.toThrow("尚未連線");
  await act(() => vi.advanceTimersByTimeAsync(10_000));
  await second;
  await act(async () => view.rerender(<Chat run={run} />));
  expect(run).toHaveBeenCalledTimes(1);
});
