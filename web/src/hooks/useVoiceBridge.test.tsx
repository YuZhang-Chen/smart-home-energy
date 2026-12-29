import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { withFanTarget } from "../components/devices/FanControl";
import { useVoiceBridge } from "./useVoiceBridge";

type Utterance = { text: string; onend?: () => void; onerror?: () => void };
let current: Utterance | null = null;
const send = vi.fn<(text: string) => Promise<string>>();

function mockMic(getUserMedia: () => Promise<unknown>) {
  const mock = vi.fn(getUserMedia);
  Object.defineProperty(navigator, "mediaDevices", { value: { getUserMedia: mock }, configurable: true });
  return mock;
}

beforeEach(() => {
  current = null;
  send.mockReset().mockResolvedValue("好的");
  vi.stubGlobal("SpeechSynthesisUtterance", class { constructor(public text: string) {} });
  vi.stubGlobal("speechSynthesis", {
    cancel: () => {
      const old = current;
      current = null;
      old?.onerror?.();
    },
    speak: (utterance: Utterance) => {
      current = utterance;
    },
  });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("useVoiceBridge", () => {
  it("can retry the microphone after permission is denied", async () => {
    const mic = mockMic(() => Promise.reject(new Error("denied")));
    const { result } = renderHook(() => useVoiceBridge(send));
    await act(() => result.current.startMic());
    expect(result.current).toMatchObject({ speakerState: "error", busy: false });
    await act(() => result.current.startMic());
    expect(mic).toHaveBeenCalledTimes(2);
  });

  it("opens only one stream while permission is pending", async () => {
    const mic = mockMic(() => new Promise(() => {}));
    const { result } = renderHook(() => useVoiceBridge(send));
    await act(async () => {
      void result.current.startMic();
      void result.current.startMic();
    });
    expect(mic).toHaveBeenCalledTimes(1);
    expect(result.current.busy).toBe(true);
  });

  it("releases a stream that is granted after unmount", async () => {
    const stop = vi.fn();
    let grant: (stream: unknown) => void = () => {};
    mockMic(() => new Promise((resolve) => (grant = resolve)));
    const { result, unmount } = renderHook(() => useVoiceBridge(send));
    await act(async () => void result.current.startMic());
    unmount();
    await act(async () => grant({ getTracks: () => [{ stop }] }));
    expect(stop).toHaveBeenCalledTimes(1);
  });

  it("rejects overlapping commands and accepts a new one while replying", async () => {
    let finish: (reply: string) => void = () => {};
    send.mockReturnValueOnce(new Promise((resolve) => (finish = resolve)));
    const { result } = renderHook(() => useVoiceBridge(send));
    await act(async () => void result.current.speakAndSend("開燈"));
    await act(async () => void result.current.speakAndSend("關冷氣"));
    expect(current?.text).toBe("開燈");
    await act(async () => current?.onend?.());
    expect(result.current).toMatchObject({ speakerState: "processing", busy: true });
    await act(async () => finish("請問您要操作哪一台？"));
    expect(result.current).toMatchObject({ speakerState: "replying", busy: false });
    expect(current?.text).toBe("請問您要操作哪一台？");
    expect(send).toHaveBeenCalledTimes(1);

    await act(async () => void result.current.speakAndSend("關冷氣"));
    expect(result.current).toMatchObject({ speakerState: "listening", busy: true });
  });

  it("still sends when speech synthesis never fires an event, and recovers from errors", async () => {
    vi.useFakeTimers();
    send.mockRejectedValueOnce(new Error("後端忙碌"));
    const { result } = renderHook(() => useVoiceBridge(send));
    await act(async () => void result.current.speakAndSend("開燈"));
    await act(() => vi.advanceTimersByTimeAsync(6000));
    expect(result.current).toMatchObject({ speakerState: "error", busy: false, errorText: "後端忙碌" });
    await act(() => vi.advanceTimersByTimeAsync(3500));
    expect(result.current.speakerState).toBe("idle");
  });
});

it("adds the open panel's fan number unless the text names a fan", () => {
  for (const text of ["風速 2 檔", "切換一般風", "定時 1 小時", "定時兩個小時"])
    expect(withFanTarget(text, "fan-2")).toBe(`2號電風扇：${text}`);
  for (const text of ["1號電風扇開 3 檔", "兩台電風扇都開", "第二台關掉"])
    expect(withFanTarget(text, "fan-2")).toBe(text);
});
