import { memo, useCallback, useEffect, useRef } from "react";
import { CopilotChatInput, useAgent, type CopilotChatInputProps } from "@copilotkit/react-core/v2";
import { convertAudioBlobToWav } from "../../utils/audioWav";
import { registerVoiceSubmit, submitAndAwaitReply, type ChatAgent } from "./voiceSubmit";

const NO_UPDATES: [] = [];

export const VoiceChatInput: typeof CopilotChatInput = Object.assign(
  memo(function VoiceChatInput(props: CopilotChatInputProps) {
    const originalOnFinish = props.onFinishTranscribeWithAudio;
    const { agent } = useAgent({ updates: NO_UPDATES });
    const canSubmit = Boolean(props.onSubmitMessage);
    const latest = useRef(props);
    useEffect(() => {
      latest.current = props;
    });

    useEffect(() => {
      if (!canSubmit) return;
      return registerVoiceSubmit(async (text) => {
        const draft = latest.current.value ?? "";
        const restore = (value: string) => draft && latest.current.onChange?.(value);
        const result = submitAndAwaitReply(
          agent as ChatAgent,
          (value) => latest.current.onSubmitMessage?.(value),
          text,
        );
        // 送出會清空輸入框，把使用者打到一半的草稿放回去
        restore(draft);
        try {
          return await result;
        } catch (error) {
          // 未送出時 CopilotKit 會把指令填回輸入框，避免蓋掉草稿
          const current = latest.current.value ?? "";
          restore(current === text ? draft : current);
          throw error;
        }
      });
    }, [agent, canSubmit]);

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
