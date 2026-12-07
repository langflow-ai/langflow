import {
  Trans as TransComponent,
  type TransProps,
  useTranslation,
} from "react-i18next";
import { VoiceReplyPlayer } from "@/components/core/voiceClip/VoiceClipControls";
import { useVoiceClipStore } from "@/components/core/voiceClip/voice-clip-store";
import { Button } from "@/components/ui/button";
import Loading from "@/components/ui/loading";
import useFlowStore from "@/stores/flowStore";
import LiveVoiceButton from "./live-voice-button";

const Trans = TransComponent as unknown as React.FC<TransProps<string>>;

interface NoInputViewProps {
  isBuilding: boolean;
  sendMessage: () => Promise<void>;
  stopBuilding: () => void;
}

const NoInputView = ({
  isBuilding,
  sendMessage,
  stopBuilding,
}: NoInputViewProps) => {
  const { t } = useTranslation();
  const isVoiceFlow = useFlowStore((state) =>
    state.nodes.some((node) => node.data?.type === "VoiceInput"),
  );
  // Run flow with a recorded clip makes a voice call; its spoken reply plays here.
  const voiceRunPhase = useVoiceClipStore((state) => state.runPhase);
  const voiceOutputId = useFlowStore(
    (state) =>
      state.nodes.find((node) => node.data?.type === "VoiceOutput")?.id,
  );
  return (
    <div className="flex h-full w-full flex-col items-center justify-center">
      <div className="relative flex w-full flex-col items-center justify-center gap-3 rounded-md border border-input bg-muted p-2 py-4">
        {!isBuilding ? (
          <div className="flex items-center gap-3">
            <Button
              data-testid="button-send"
              className="font-semibold"
              onClick={sendMessage}
            >
              {t("playground.runFlow")}
            </Button>
            {/* A voice-only flow has no Chat Input; its calls start here. */}
            <LiveVoiceButton isBuilding={isBuilding} />
          </div>
        ) : (
          <Button
            onClick={stopBuilding}
            data-testid="button-stop"
            unstyled
            className="form-modal-send-button cursor-pointer bg-muted text-foreground hover:bg-secondary-hover dark:hover:bg-input"
          >
            <div className="flex items-center gap-2 rounded-md text-sm font-medium">
              {t("flowBuild.stop")}
              <Loading className="h-4 w-4" />
            </div>
          </Button>
        )}

        {voiceRunPhase !== "idle" && (
          <p
            className="flex items-center gap-2 text-sm text-muted-foreground"
            role="status"
            data-testid="voice-run-phase"
          >
            <Loading className="h-4 w-4" />
            {t(`voiceClip.phase.${voiceRunPhase}`)}
          </p>
        )}
        {voiceOutputId && voiceRunPhase === "idle" && !isBuilding && (
          <div className="w-full max-w-sm">
            <VoiceReplyPlayer nodeId={voiceOutputId} />
          </div>
        )}

        <p className="text-muted-foreground text-sm">
          {isVoiceFlow ? (
            t("playground.voiceInputHint")
          ) : (
            <Trans
              i18nKey="playground.noInputHint"
              components={{
                1: (
                  <a
                    className="underline underline-offset-4"
                    target="_blank"
                    href="https://docs.langflow.org/components-io#chat-input"
                    rel="noopener noreferrer"
                  />
                ),
              }}
            />
          )}
        </p>
      </div>
    </div>
  );
};

export default NoInputView;
