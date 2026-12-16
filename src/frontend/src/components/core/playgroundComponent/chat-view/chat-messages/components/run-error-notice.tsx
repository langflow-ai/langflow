import { useTranslation } from "react-i18next";
import { ForwardedIconComponent } from "@/components/common/genericIconComponent";
import { Button } from "@/components/ui/button";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { usePlaygroundStore } from "@/stores/playgroundStore";

/**
 * Why the last send in this flow's chat failed, shown until the user dismisses
 * it or sends again. Styled like the chat's error card.
 */
export function RunErrorNotice() {
  const { t } = useTranslation();
  const runError = usePlaygroundStore((state) => state.runError);
  const setRunError = usePlaygroundStore((state) => state.setRunError);
  const flowId = useFlowsManagerStore((state) => state.currentFlowId);
  const message =
    runError?.flowId === flowId ? runError.message.trim() : undefined;

  if (!message) return null;

  return (
    <div
      role="alert"
      data-testid="run-error-notice"
      className="my-2 flex w-full min-w-0 items-start gap-2 rounded-xl border border-border/70 bg-primary-foreground p-3 text-sm text-foreground shadow-sm ring-1 ring-inset ring-destructive/15"
    >
      <ForwardedIconComponent
        name="Indicator"
        className="mt-1.5 h-[6px] w-[6px] shrink-0 text-destructive"
        aria-hidden="true"
      />
      <div className="min-w-0 flex-1">
        <p className="text-xs text-muted-foreground">
          {t("humanInput.runFailed")}
        </p>
        <p
          data-testid="run-error-notice-text"
          className="mt-1 max-h-60 overflow-y-auto whitespace-pre-line [overflow-wrap:anywhere]"
        >
          {message}
        </p>
      </div>
      <Button
        variant="ghost"
        size="iconSm"
        aria-label={t("alerts.dismissAlert")}
        onClick={() => setRunError(null)}
      >
        <ForwardedIconComponent name="X" aria-hidden="true" />
      </Button>
    </div>
  );
}
