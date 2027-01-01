import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import TriggerEventsPanel from "@/components/core/triggers/eventsDrawer/TriggerEventsPanel";
import { useFlowTriggers } from "@/components/core/triggers/hooks/use-node-trigger";
import { Button } from "@/components/ui/button";
import Loading from "@/components/ui/loading";
import { useSidebar } from "@/components/ui/sidebar";
import useFlowStore from "@/stores/flowStore";

/** The flow page's Trigger events section: its trigger's events, full page. */
export default function TriggerEventsMainContent() {
  const { t } = useTranslation();
  const { setActiveSection } = useSidebar();
  const nodes = useFlowStore((state) => state.nodes);
  const { data: triggers, isLoading, isError, refetch } = useFlowTriggers();
  // A flow has one trigger node, but its history can contain several removed
  // nodes. Match the canvas first. API-created triggers have no node.
  const trigger =
    triggers?.find((row) => nodes.some((node) => node.id === row.node_id)) ??
    triggers?.find((row) => row.node_id === null);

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

  if (isError && !triggers) {
    return (
      <div className="flex h-full w-full flex-col items-center justify-center gap-2">
        {title}
        <p className="text-sm text-destructive" role="alert">
          {t("triggers.errors.load")}
        </p>
        <Button variant="outline" size="sm" onClick={() => void refetch()}>
          {t("common.retry")}
        </Button>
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
      <TriggerEventsPanel
        trigger={trigger}
        title={title}
        onExit={() => setActiveSection("components")}
      />
    </div>
  );
}
