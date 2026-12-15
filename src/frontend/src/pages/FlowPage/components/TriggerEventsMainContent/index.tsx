import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import TriggerEventsPanel from "@/components/core/triggers/eventsDrawer/TriggerEventsPanel";
import Loading from "@/components/ui/loading";
import { useTriggersQuery } from "@/controllers/API/queries/triggers";
import useFlowsManagerStore from "@/stores/flowsManagerStore";

/** The flow page's Trigger events section: its trigger's events, full page. */
export default function TriggerEventsMainContent() {
  const { t } = useTranslation();
  const flowId = useFlowsManagerStore((state) => state.currentFlowId);
  // Same query as the canvas nodes, so one poll serves both. A flow holds at
  // most one trigger.
  const { data: triggers, isLoading } = useTriggersQuery(
    { flowId },
    { enabled: Boolean(flowId) },
  );
  const trigger = triggers?.[0] ?? null;

  const title = (
    <h2 className="flex items-center gap-2 text-sm font-semibold">
      <ForwardedIconComponent
        name="Zap"
        aria-hidden="true"
        className="h-4 w-4 text-muted-foreground"
      />
      {t("sidebar.nav.triggerEvents")}
    </h2>
  );

  if (isLoading) {
    return (
      <div className="flex h-full w-full items-center justify-center">
        <Loading size={64} className="text-primary" />
      </div>
    );
  }

  if (!trigger) {
    return (
      <div
        className="flex h-full w-full flex-col items-center justify-center gap-2 bg-muted/30 p-6 text-center"
        data-testid="trigger-events-no-triggers"
      >
        {title}
        <p className="text-sm text-muted-foreground">
          {t("triggers.events.noTriggers")}
        </p>
      </div>
    );
  }

  return (
    <div
      className="h-full w-full bg-muted/30"
      data-testid="trigger-events-page"
    >
      <TriggerEventsPanel trigger={trigger} title={title} />
    </div>
  );
}
