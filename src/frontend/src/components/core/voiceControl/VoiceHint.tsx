import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import useFlowBuilderWelcomeStore from "@/stores/flowBuilderWelcomeStore";
import { usePlaygroundStore } from "@/stores/playgroundStore";
import { useVoiceControlStore } from "@/stores/voiceControlStore";

const DELAY_MS = 2000;

/** Whether to introduce the assistant: until the person uses it, hides it or closes the hint. */
export function useVoiceHint(): boolean {
  const discovered = useVoiceControlStore((state) => state.discovered);
  const status = useVoiceControlStore((state) => state.status);
  const markDiscovered = useVoiceControlStore((state) => state.markDiscovered);
  const welcomeOpen = useFlowBuilderWelcomeStore((state) => state.isOpen);
  const playgroundOpen = usePlaygroundStore((state) => state.isOpen);
  const [waited, setWaited] = useState(false);

  useEffect(() => {
    if (discovered) return;
    const timer = setTimeout(() => setWaited(true), DELAY_MS);
    return () => clearTimeout(timer);
  }, [discovered]);

  useEffect(() => {
    if (status !== "idle" && !discovered) markDiscovered();
  }, [status, discovered, markDiscovered]);

  return waited && !discovered && !welcomeOpen && !playgroundOpen;
}

/** Introduces the assistant once, next to the orb. */
export function VoiceHint() {
  const { t } = useTranslation();
  const markDiscovered = useVoiceControlStore((state) => state.markDiscovered);

  return (
    <div
      data-testid="voice-control-hint"
      // Placed against the sleeping orb, which is drawn 52px wide in the corner of its box.
      className="pointer-events-auto absolute bottom-[26px] right-[60px] flex w-max max-w-[calc(100vw-8rem)] translate-y-1/2 items-center gap-2 rounded-md bg-muted py-1 pl-2 pr-3 text-sm font-medium text-foreground shadow-md"
    >
      <button
        type="button"
        aria-label={t("voiceControl.closeHint")}
        onClick={markDiscovered}
        data-testid="voice-control-hint-dismiss"
        className="flex h-6 w-6 shrink-0 items-center justify-center rounded text-muted-foreground transition-colors hover:bg-muted-foreground/10 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <ForwardedIconComponent name="X" className="h-3.5 w-3.5" />
      </button>
      <span>{t("voiceControl.hint")}</span>
    </div>
  );
}
