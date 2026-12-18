import { useTranslation } from "react-i18next";
import type { TriggerRead } from "@/controllers/API/queries/triggers";
import { BlockableButton } from "../BlockableButton";
import {
  availabilityOf,
  blockedReasonKey,
} from "../helpers/trigger-presentation";

export interface TriggerEventsEmptyProps {
  trigger: TriggerRead;
  filtered: boolean;
  busy: boolean;
  onTest: () => void;
}

/** No events to show: one line, plus the test event that fills the ledger. */
export function TriggerEventsEmpty({
  trigger,
  filtered,
  busy,
  onTest,
}: TriggerEventsEmptyProps) {
  const { t } = useTranslation();
  const test = filtered ? undefined : availabilityOf(trigger, "test");
  return (
    <div
      className="flex h-full min-h-40 flex-col items-center justify-center gap-3 text-center"
      data-testid="trigger-events-empty"
    >
      <p className="text-sm text-muted-foreground">
        {t(
          filtered ? "triggers.events.emptyFiltered" : "triggers.events.empty",
        )}
      </p>
      {test && (
        <BlockableButton
          variant="outline"
          size="sm"
          blockedReason={
            test.blockedReason ? t(blockedReasonKey(test.blockedReason)) : null
          }
          loading={busy}
          onClick={onTest}
          data-testid="trigger-events-send-test"
        >
          {t("triggers.actions.test")}
        </BlockableButton>
      )}
    </div>
  );
}

export default TriggerEventsEmpty;
