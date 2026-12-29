import { flushSync } from "react-dom";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import ShadTooltip from "@/components/common/shadTooltipComponent";
import { Button } from "@/components/ui/button";
import { useUtilityStore } from "@/stores/utilityStore";
import { useVoiceControlStore } from "@/stores/voiceControlStore";
import { focusOrb } from "./orb-focus";
import { useVoiceAvailable } from "./use-voice-available";

function ShowButton() {
  const { t } = useTranslation();
  const setDismissed = useVoiceControlStore((state) => state.setDismissed);
  if (!useVoiceAvailable()) return null;

  return (
    <ShadTooltip content={t("voiceControl.show")} side="bottom">
      <Button
        unstyled
        aria-label={t("voiceControl.show")}
        onClick={(event) => {
          flushSync(() => setDismissed(false));
          // Zero means the keyboard pressed it; this button is gone now.
          if (event.detail === 0) focusOrb();
        }}
        data-testid="voice-control-show"
      >
        <div className="hit-area-hover group rounded-md px-2 py-2 text-muted-foreground">
          <ForwardedIconComponent
            name="AudioLines"
            className="side-bar-button-size h-4 w-4 group-hover:text-primary"
            strokeWidth={2}
          />
        </div>
      </Button>
    </ShadTooltip>
  );
}

/** Brings the assistant back after the person hid it. */
export function VoiceHeaderButton() {
  const enabled = useUtilityStore((state) => state.voiceControlEnabled);
  const dismissed = useVoiceControlStore((state) => state.dismissed);
  return enabled && dismissed ? <ShowButton /> : null;
}
