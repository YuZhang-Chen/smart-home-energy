import { memo, useCallback } from "react";
import { CopilotChatInput, type CopilotChatInputProps } from "@copilotkit/react-core/v2";
import { convertAudioBlobToWav } from "../../utils/audioWav";

export const VoiceChatInput: typeof CopilotChatInput = Object.assign(
  memo(function VoiceChatInput(props: CopilotChatInputProps) {
    const originalOnFinish = props.onFinishTranscribeWithAudio;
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
