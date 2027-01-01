import { useTranslation } from "react-i18next";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import {
  type TriggerRead,
  useTriggerQuery,
} from "@/controllers/API/queries/triggers";
import TriggerEventsPanel from "./TriggerEventsPanel";

export interface TriggerEventsDrawerProps {
  trigger: TriggerRead | null;
  onOpenChange: (open: boolean) => void;
  initialEventId?: string | null;
}

/** The events panel in a side drawer, for surfaces without a flow page. */
export function TriggerEventsDrawer({
  trigger: opened,
  onOpenChange,
  initialEventId,
}: TriggerEventsDrawerProps) {
  const { t } = useTranslation();
  // The opener hands over a snapshot; the drawer keeps it live.
  const live = useTriggerQuery(opened?.id);
  // The single-trigger route omits list-only fields such as flow_name.
  const trigger = opened
    ? live.data
      ? {
          ...opened,
          ...live.data,
          flow_name: live.data.flow_name ?? opened.flow_name,
        }
      : opened
    : null;

  return (
    <Dialog open={opened !== null} onOpenChange={onOpenChange}>
      <DialogContent
        className="right-0 top-0 h-full max-h-screen w-full max-w-5xl gap-0 overflow-hidden rounded-none p-0 sm:rounded-l-xl"
        hideTitle
        hideDescription
        aria-describedby={undefined}
        data-testid="trigger-events-drawer"
      >
        {trigger && (
          <TriggerEventsPanel
            trigger={trigger}
            initialEventId={initialEventId}
            title={
              <DialogTitle className="truncate pr-8 text-base md:pr-0">
                {t("triggers.events.title", {
                  name: trigger.flow_name ?? trigger.name,
                })}
              </DialogTitle>
            }
            detailClassName="md:pr-12"
            onExit={() => onOpenChange(false)}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}

export default TriggerEventsDrawer;
