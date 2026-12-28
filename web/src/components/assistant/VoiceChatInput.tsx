import { memo, useCallback, useEffect } from "react";
import { CopilotChatInput, type CopilotChatInputProps } from "@copilotkit/react-core/v2";
import { convertAudioBlobToWav } from "../../utils/audioWav";

type SubmitHandler = (value: string) => void | Promise<void>;
let activeSubmit: SubmitHandler | null = null;
let pendingVoiceText: string | null = null;

export function submitVoiceMessageToChat(text: string): boolean {
  const clean = text.trim();
  if (!clean) return false;
  if (activeSubmit) {
    void activeSubmit(clean);
    return true;
  }
  pendingVoiceText = clean;
  return true;
}

export const VoiceChatInput: typeof CopilotChatInput = Object.assign(
  memo(function VoiceChatInput(props: CopilotChatInputProps) {
    const originalOnFinish = props.onFinishTranscribeWithAudio;
    const submitFn = props.onSubmitMessage as SubmitHandler | undefined;

    useEffect(() => {
      if (!submitFn) return;
      activeSubmit = submitFn;
      if (pendingVoiceText) {
        const queued = pendingVoiceText;
        pendingVoiceText = null;
        void submitFn(queued);
      }
      return () => {
        if (activeSubmit === submitFn) activeSubmit = null;
      };
    }, [submitFn]);

    const wrappedOnFinish = useCallback(
      async (audioBlob: Blob) => {
        if (!originalOnFinish) return;
        const wavBlob = await convertAudioBlobToWav(audioBlob);
        await originalOnFinish(wavBlob);
      },
      [originalOnFinish],
    );
    return (
      <CopilotChatInput
        {...props}
        onFinishTranscribeWithAudio={originalOnFinish ? wrappedOnFinish : undefined}
      />
    );
  }),
  CopilotChatInput,
);
