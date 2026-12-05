import { motion, type TargetAndTransition } from "framer-motion";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import ShadTooltip from "@/components/common/shadTooltipComponent";
import { Button } from "@/components/ui/button";
import useAlertStore from "@/stores/alertStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { useSessionManagerStore } from "@/stores/sessionManagerStore";
import { cn } from "@/utils/utils";
import { type LiveVoiceState, useLiveVoice } from "../hooks/use-live-voice";

const STATE_LABEL_KEY: Record<Exclude<LiveVoiceState, "idle">, string> = {
  connecting: "chat.liveVoiceConnecting",
  listening: "chat.liveVoiceListening",
  thinking: "chat.liveVoiceThinking",
  speaking: "chat.liveVoiceSpeaking",
};

// How the orb breathes in each state: louder motion means the agent is talking.
const ORB_ANIMATION: Record<
  Exclude<LiveVoiceState, "idle">,
  TargetAndTransition
> = {
  connecting: { scale: 1, opacity: [0.4, 0.8, 0.4] },
  listening: { scale: [1, 1.05, 1], opacity: 1 },
  thinking: { scale: [1, 0.94, 1], opacity: [1, 0.7, 1] },
  speaking: { scale: [1, 1.16, 1], opacity: 1 },
};
const ORB_DURATION: Record<Exclude<LiveVoiceState, "idle">, number> = {
  connecting: 1.4,
  listening: 2.4,
  thinking: 1,
  speaking: 0.6,
};

const TELEPROMPTER_FADE = {
  maskImage: "linear-gradient(to bottom, transparent, black 40%)",
  WebkitMaskImage: "linear-gradient(to bottom, transparent, black 40%)",
};

const LiveVoiceButton = ({ isBuilding }: { isBuilding: boolean }) => {
  const { t } = useTranslation();
  const flowId = useFlowsManagerStore((state) => state.currentFlowId);
  // Only a flow built for calls (it has a Voice Input node) gets the live voice button.
  const isVoiceFlow = useFlowStore((state) =>
    state.nodes.some((node) => node.data?.type === "VoiceInput"),
  );
  const sessionId = useSessionManagerStore((s) => s.activeSessionId);
  const setErrorData = useAlertStore((state) => state.setErrorData);
  const supported =
    typeof RTCPeerConnection !== "undefined" &&
    !!navigator.mediaDevices?.getUserMedia;

  const { state, caption, start, stop } = useLiveVoice({
    flowId,
    sessionId,
    onError: (message) =>
      setErrorData({ title: t("chat.liveVoiceError"), list: [message] }),
  });
  const active = state !== "idle";
  const tooltip = !supported
    ? t("chat.voiceInputNotSupported")
    : active
      ? t("chat.liveVoiceEnd")
      : t("chat.liveVoice");

  if (!isVoiceFlow) return null;

  return (
    <>
      <ShadTooltip styleClasses="z-50" side="top" content={tooltip}>
        <div>
          <Button
            disabled={!supported || (isBuilding && !active)}
            className={cn(
              "flex h-7 w-7 items-center justify-center px-0 transition-all duration-200",
              active
                ? "text-primary"
                : "text-muted-foreground hover:text-primary",
              !supported && "cursor-not-allowed opacity-50",
            )}
            onClick={(e) => {
              e.stopPropagation();
              if (active) stop();
              else void start();
            }}
            unstyled
            data-testid="live-voice-button"
            aria-label={tooltip}
            aria-pressed={active}
          >
            <ForwardedIconComponent
              className="h-[18px] w-[18px]"
              name="AudioLines"
            />
          </Button>
        </div>
      </ShadTooltip>

      {active &&
        createPortal(
          <motion.div
            drag
            dragMomentum={false}
            initial={{ opacity: 0, scale: 0.6 }}
            animate={{ opacity: 1, scale: 1 }}
            className="fixed bottom-36 right-12 z-50 flex w-44 cursor-grab flex-col items-center gap-2 active:cursor-grabbing"
            data-testid="live-voice-orb"
            role="status"
            aria-live="polite"
          >
            <div className="relative">
              <motion.div
                className={cn(
                  "h-20 w-20 rounded-full bg-primary shadow-lg",
                  state === "thinking" && "bg-muted-foreground",
                )}
                animate={ORB_ANIMATION[state]}
                transition={{
                  duration: ORB_DURATION[state],
                  repeat: Number.POSITIVE_INFINITY,
                  ease: "easeInOut",
                }}
              />
              <Button
                unstyled
                onClick={stop}
                className="absolute -right-1 -top-1 flex h-6 w-6 items-center justify-center rounded-full border border-border bg-background text-muted-foreground shadow hover:text-destructive"
                aria-label={t("chat.liveVoiceEnd")}
                data-testid="live-voice-end"
              >
                <ForwardedIconComponent name="X" className="h-3.5 w-3.5" />
              </Button>
            </div>
            <span className="text-xs font-medium text-foreground">
              {t(STATE_LABEL_KEY[state])}
            </span>
            {caption && (
              // Teleprompter: the box keeps three lines and pins the text to its
              // bottom, so new words push older lines up and out under a fade.
              <div
                className="flex h-[4.5rem] w-full flex-col justify-end overflow-hidden rounded-md bg-background/90 px-2 py-1 shadow-sm"
                style={TELEPROMPTER_FADE}
                data-testid="live-voice-caption"
              >
                <p className="text-center text-xs leading-5 text-muted-foreground">
                  {caption}
                </p>
              </div>
            )}
          </motion.div>,
          document.body,
        )}
    </>
  );
};

export default LiveVoiceButton;
