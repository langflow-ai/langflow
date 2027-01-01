import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import ShadTooltip from "@/components/common/shadTooltipComponent";
import { Button } from "@/components/ui/button";
import {
  Popover,
  PopoverContentWithoutPortal,
  PopoverTrigger,
} from "@/components/ui/popover";
import type { TriggerRead } from "@/controllers/API/queries/triggers";
import { useTriggerPollingInterval } from "@/controllers/API/queries/triggers";
import {
  openTriggerEvents,
  useTriggerInspectorStore,
} from "@/stores/triggerInspectorStore";
import { cn } from "@/utils/utils";
import TriggerEventsDrawer from "./eventsDrawer";
import { formatRelativeTime } from "./helpers/format-relative-time";
import { openCaptureOf } from "./helpers/trigger-capture";
import {
  availabilityOf,
  badgeLabelKey,
  badgeStateOf,
  blockedReasonKey,
  parseServerTime,
  TRIGGER_BADGE_STYLE,
  transportOf,
} from "./helpers/trigger-presentation";
import { useCaptureOutcome } from "./hooks/use-capture-outcome";
import { useNodeTrigger } from "./hooks/use-node-trigger";
import { useTriggerActionRunner } from "./hooks/use-trigger-action-runner";
import TriggerListenControl from "./TriggerListenControl";
import TriggerStatusSummary from "./TriggerStatusSummary";
import TriggerTransportLabel from "./TriggerTransportLabel";

/**
 * A1/B1: the trigger's state in the node header. Opens a popover with the
 * reason, the one fix, and the actions the server allows; unavailable ones
 * stay visible with their reason. While a capture is open on a trigger that
 * is on, the badge reads "Listening" in the state's own style. Once the
 * trigger leaves `active` the badge reads its state, which says why the
 * window can no longer capture, even before the server ends the window.
 *
 * The node's events drawer lives here. The node body opens it
 * through the inspector store.
 */
export function TriggerNodeBadge({ trigger }: { trigger: TriggerRead }) {
  const { t, i18n } = useTranslation();
  const interval = useTriggerPollingInterval();
  const popoverRef = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const inspectedTriggerId = useTriggerInspectorStore(
    (state) => state.triggerId,
  );
  const inspectedEventId = useTriggerInspectorStore((state) => state.eventId);
  const openInspector = useTriggerInspectorStore((state) => state.open);
  const closeInspector = useTriggerInspectorStore((state) => state.close);
  const inspecting = inspectedTriggerId === trigger.id;
  const runner = useTriggerActionRunner({
    onViewEvents: (row) => openTriggerEvents(row.id),
  });
  useCaptureOutcome(trigger);
  // Leaving the flow must not leave its drawer queued to open elsewhere.
  useEffect(
    () => () => {
      const inspector = useTriggerInspectorStore.getState();
      if (inspector.triggerId === trigger.id) inspector.close();
    },
    [trigger.id],
  );
  const badgeState = badgeStateOf(trigger.state, trigger.reason);
  const style = TRIGGER_BADGE_STYLE[badgeState];
  const label = openCaptureOf(trigger)
    ? t("triggers.node.listening")
    : t(badgeLabelKey(badgeState));
  const lastFired = parseServerTime(trigger.last_fired_at);
  const busy = runner.busyId === trigger.id;
  const test = availabilityOf(trigger, "test");

  return (
    <>
      <Popover open={open} onOpenChange={setOpen}>
        {/* Icon only, so the node keeps room for its name; the state is the tooltip and the accessible name. */}
        <ShadTooltip content={label} side="top" ariaDescribedBy={undefined}>
          <PopoverTrigger asChild>
            <button
              type="button"
              className={cn(
                "nodrag flex h-6 w-6 shrink-0 items-center justify-center rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                style.className,
              )}
              aria-label={t("triggers.node.badgeAria", { state: label })}
              data-testid="trigger-node-badge"
              data-state={trigger.state}
            >
              <ForwardedIconComponent
                name={style.icon}
                aria-hidden="true"
                className={cn(
                  "h-3.5 w-3.5",
                  badgeState === "pending" && "motion-safe:animate-spin",
                )}
              />
            </button>
          </PopoverTrigger>
        </ShadTooltip>
        {/* Non-portaled so the popover follows the canvas transform. */}
        <PopoverContentWithoutPortal
          ref={popoverRef}
          // Focus the details first. Focusing Send Test Event on open also
          // opens its tooltip over the last event. Tab still reaches it.
          onOpenAutoFocus={(event) => {
            event.preventDefault();
            popoverRef.current?.focus({ preventScroll: true });
          }}
          side="bottom"
          align="end"
          className="nodrag nopan nowheel flex w-80 cursor-auto flex-col gap-3 p-4"
          aria-label={t("triggers.node.details")}
          data-testid="trigger-node-popover"
        >
          <TriggerStatusSummary
            trigger={trigger}
            busy={busy}
            onFix={runner.run}
            explainRunning
          />
          <p className="text-xs text-muted-foreground">
            {t("triggers.node.polled", {
              seconds: Math.round(interval / 1000),
            })}
          </p>
          <dl className="grid grid-cols-[6rem_1fr] gap-y-1 text-xs">
            <dt className="text-muted-foreground">
              {transportOf(trigger) === "schedule"
                ? t("triggers.kind.schedule")
                : t("triggers.node.transport")}
            </dt>
            <dd>
              <TriggerTransportLabel trigger={trigger} />
            </dd>
            <dt className="text-muted-foreground">
              {t("triggers.columns.lastEvent")}
            </dt>
            <dd>
              {lastFired === null
                ? t("triggers.lastEvent.never")
                : formatRelativeTime(lastFired, i18n.language)}
            </dd>
          </dl>
          <div className="flex flex-wrap items-center gap-2">
            {test && (
              <ShadTooltip
                content={
                  test.blockedReason
                    ? t(blockedReasonKey(test.blockedReason))
                    : t("triggers.actions.testTooltip")
                }
              >
                <Button
                  size="xs"
                  variant="outline"
                  aria-disabled={test.blockedReason ? true : undefined}
                  aria-description={
                    test.blockedReason
                      ? t(blockedReasonKey(test.blockedReason))
                      : undefined
                  }
                  className={cn(
                    "min-h-7 whitespace-normal px-2 text-xs",
                    test.blockedReason &&
                      "cursor-not-allowed opacity-50 aria-disabled:pointer-events-auto",
                  )}
                  loading={busy}
                  onClick={() => {
                    if (!test.blockedReason) runner.run(trigger, "test");
                  }}
                  data-testid="trigger-node-test"
                >
                  {t("triggers.actions.test")}
                </Button>
              </ShadTooltip>
            )}
            <TriggerListenControl
              trigger={trigger}
              layout="button"
              onAction={() => setOpen(false)}
            />
            <Button
              size="xs"
              className="min-h-7 px-2 text-xs"
              variant="ghost"
              onClick={() => {
                setOpen(false);
                runner.run(trigger, "view_events");
              }}
              data-testid="trigger-node-events"
            >
              {t("triggers.actions.view_events")}
            </Button>
            {trigger.sample_event_id &&
              !availabilityOf(trigger, "stop_listening") && (
                <Button
                  size="xs"
                  className="min-h-7 px-2 text-xs"
                  variant="ghost"
                  ignoreTitleCase
                  onClick={() => {
                    setOpen(false);
                    openInspector(trigger.id, trigger.sample_event_id);
                  }}
                  data-testid="trigger-listen-view-sample"
                >
                  {t("triggers.listen.viewSample")}
                </Button>
              )}
          </div>
        </PopoverContentWithoutPortal>
      </Popover>
      <TriggerEventsDrawer
        trigger={inspecting ? trigger : null}
        initialEventId={inspecting ? inspectedEventId : null}
        onOpenChange={(next) => {
          if (!next) closeInspector();
        }}
      />
      {runner.dialogs}
    </>
  );
}

export default TriggerNodeBadge;

/** The badge for a canvas node, once its flow has been saved into a trigger row. */
export function TriggerNodeStatus({ nodeId }: { nodeId: string }) {
  const { trigger } = useNodeTrigger(nodeId);
  return trigger ? <TriggerNodeBadge trigger={trigger} /> : null;
}
