import { useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import ShadTooltip from "@/components/common/shadTooltipComponent";
import { usePlaygroundStore } from "@/stores/playgroundStore";
import {
  useVoiceControlStore,
  type VoiceErrorCode,
} from "@/stores/voiceControlStore";
import { cn } from "@/utils/utils";
import { AssistantCursor } from "./AssistantCursor";
import { ORB_ID } from "./orb-focus";
import { useVoiceControl } from "./use-voice-control";
import { useVoiceHint, VoiceHint } from "./VoiceHint";
import { VoiceOrb } from "./VoiceOrb";
import { VoiceReview } from "./VoiceReview";

// Static keys, so the translation check can see each one.
const useErrorText = (): Record<VoiceErrorCode, string> => {
  const { t } = useTranslation();
  return {
    insecure: t("voiceControl.error.insecure"),
    mic_denied: t("voiceControl.error.micDenied"),
    no_microphone: t("voiceControl.error.noMicrophone"),
    key_refused: t("voiceControl.error.keyRefused"),
    no_access: t("voiceControl.error.noAccess"),
    rate_limited: t("voiceControl.error.rateLimited"),
    blocked: t("voiceControl.error.blocked"),
    lost: t("voiceControl.error.lost"),
    failed: t("voiceControl.error.failed"),
  };
};

/** The orb shows this by moving; a screen reader needs the words. */
function useStatusText(held: boolean): string {
  const { t } = useTranslation();
  const { status, working, speaking, activity } = useVoiceControlStore();
  if (status === "idle") return "";
  if (status === "connecting") return t("voiceControl.status.connecting");
  if (activity) return t(activity);
  if (working) return t("voiceControl.status.thinking");
  if (speaking) return t("voiceControl.status.speaking");
  if (held) return t("voiceControl.status.held");
  return t("voiceControl.status.listening");
}

export function VoiceWidget() {
  const { t } = useTranslation();
  const control = useVoiceControl();
  const status = useVoiceControlStore((state) => state.status);
  const asleep = status === "idle";
  const statusText = useStatusText(control.held);
  const dismissed = useVoiceControlStore((state) => state.dismissed);
  const error = useVoiceControlStore((state) => state.error);
  const setDismissed = useVoiceControlStore((state) => state.setDismissed);
  const markDiscovered = useVoiceControlStore((state) => state.markDiscovered);
  const errorText = useErrorText();
  const hint = useVoiceHint();
  const playgroundOpen = usePlaygroundStore((state) => state.isOpen);
  const orb = useRef<HTMLButtonElement>(null);
  const panelHadFocus = useRef(false);

  // The panel leaves with the conversation; the keyboard stays in the widget.
  useEffect(() => {
    const lost = document.activeElement === document.body;
    if (asleep && panelHadFocus.current && lost) orb.current?.focus();
    panelHadFocus.current = false;
  }, [asleep]);

  if (dismissed) return null;
  const orbLabel = asleep ? t("voiceControl.start") : t("voiceControl.sleep");

  return (
    <>
      <AssistantCursor />
      <section
        aria-label={t("voiceControl.title")}
        data-voice-control
        data-testid="voice-control"
        // An open dialog closes on a press outside it, and answering the assistant is not that.
        onPointerDown={(event) => event.stopPropagation()}
        onFocus={(event) => {
          panelHadFocus.current = event.target !== orb.current;
        }}
        onBlur={() => {
          panelHadFocus.current = false;
        }}
        className={cn(
          // Only what is drawn takes clicks, so the page around the orb stays usable.
          "group/voice pointer-events-none fixed right-4 z-[60] flex flex-col items-end gap-3",
          playgroundOpen
            ? "bottom-[calc(theme(spacing.36)+env(safe-area-inset-bottom))]"
            : "bottom-[calc(theme(spacing.4)+env(safe-area-inset-bottom))]",
        )}
      >
        <div role="alert">
          {asleep && error && (
            <p
              className="pointer-events-auto max-w-80 rounded-lg border bg-background px-3 py-2 text-sm text-foreground shadow-lg"
              data-testid="voice-control-error"
            >
              {errorText[error]}
            </p>
          )}
        </div>
        <span
          role="status"
          className="sr-only"
          data-testid="voice-control-status"
        >
          {statusText}
        </span>
        {!asleep && <VoiceReview onAnswer={control.answerReview} />}
        <div className="relative">
          {asleep && hint && <VoiceHint />}
          <ShadTooltip content={orbLabel} side={hint ? "top" : "left"}>
            <button
              ref={orb}
              id={ORB_ID}
              type="button"
              aria-label={orbLabel}
              aria-pressed={!asleep}
              onClick={asleep ? () => void control.start() : control.end}
              data-testid="voice-control-orb"
              data-status={status}
              className={cn(
                "voice-orb pointer-events-auto block h-[72px] w-[72px] rounded-full focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2",
                asleep && "voice-orb-asleep",
                status === "connecting" && "voice-orb-connecting",
              )}
            >
              <VoiceOrb status={status} />
            </button>
          </ShadTooltip>
          {asleep && (
            <button
              type="button"
              aria-label={t("voiceControl.hide")}
              onClick={() => {
                markDiscovered();
                setDismissed(true);
              }}
              data-testid="voice-control-hide"
              className="pointer-events-auto absolute -right-1 top-3 flex h-6 w-6 items-center justify-center rounded-full border bg-background text-muted-foreground opacity-0 transition-opacity hover:text-foreground focus-visible:opacity-100 group-focus-within/voice:opacity-100 group-hover/voice:opacity-100 pointer-coarse:opacity-100"
            >
              <ForwardedIconComponent name="X" className="h-3 w-3" />
            </button>
          )}
        </div>
      </section>
    </>
  );
}
