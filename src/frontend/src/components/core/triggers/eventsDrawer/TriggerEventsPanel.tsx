import { type ReactNode, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { getAxiosErrorDetail } from "@/controllers/API/helpers/get-axios-error-message";
import {
  type TriggerEventRead,
  type TriggerRead,
  useReplayTriggerEventMutation,
  useTriggerEventQuery,
  useTriggerEventsQuery,
} from "@/controllers/API/queries/triggers";
import useAlertStore from "@/stores/alertStore";
import { cn } from "@/utils/utils";
import { useInspectRunOnCanvas } from "../hooks/use-inspect-run-on-canvas";
import { useTriggerActionRunner } from "../hooks/use-trigger-action-runner";
import TriggerStateBadge from "../TriggerStateBadge";
import TriggerTransportLabel from "../TriggerTransportLabel";
import {
  TRIGGER_EVENT_FILTERS,
  type TriggerEventFilter,
} from "./event-helpers";
import ReplayConfirmDialog from "./ReplayConfirmDialog";
import TriggerEventDetail from "./TriggerEventDetail";
import TriggerEventList from "./TriggerEventList";
import TriggerEventsEmpty from "./TriggerEventsEmpty";
import TriggerRunDialog from "./trigger-run-dialog";

export interface TriggerEventsPanelProps {
  trigger: TriggerRead;
  /** The surface's heading: a dialog title or a page heading. */
  title: ReactNode;
  detailClassName?: string;
  initialEventId?: string | null;
  onExit: () => void;
}

/**
 * B4/B5: the trigger's ledger with filters beside the selected event's
 * normalized payload, run link, and replay that shows the new linked event.
 */
export function TriggerEventsPanel({
  trigger,
  title,
  detailClassName,
  initialEventId = null,
  onExit,
}: TriggerEventsPanelProps) {
  const { t } = useTranslation();
  const setErrorData = useAlertStore((state) => state.setErrorData);
  const setSuccessData = useAlertStore((state) => state.setSuccessData);
  const [filter, setFilter] = useState<TriggerEventFilter>("all");
  const [selectedId, setSelectedId] = useState<string | null>(initialEventId);
  const [runFor, setRunFor] = useState<TriggerEventRead | null>(null);
  const [replayTarget, setReplayTarget] = useState<TriggerEventRead | null>(
    null,
  );
  const replay = useReplayTriggerEventMutation();
  const runner = useTriggerActionRunner();
  const inspectRunOnCanvas = useInspectRunOnCanvas();

  const triggerId = trigger.id;
  useEffect(() => {
    setFilter("all");
    setSelectedId(initialEventId);
    setRunFor(null);
    setReplayTarget(null);
  }, [triggerId, initialEventId]);

  // The newest events, always loaded: lineage and the open run read them.
  const allQuery = useTriggerEventsQuery(triggerId);
  // A filter is applied by the server, so it searches every event, not only
  // the loaded page, and "Load older" pages through matches.
  const serverFilter = filter === "all" ? undefined : filter;
  const filteredQuery = useTriggerEventsQuery(triggerId, {
    filter: serverFilter,
    enabled: serverFilter !== undefined,
  });
  const eventsQuery = serverFilter ? filteredQuery : allQuery;
  const visible = eventsQuery.data ?? [];
  // The event the panel was opened on, such as a captured sample, while it
  // is still selected. When it is older than the loaded page it is fetched on
  // its own, and the panel waits for it rather than flash the newest event.
  const requestedId =
    serverFilter === undefined &&
    selectedId !== null &&
    selectedId === initialEventId
      ? selectedId
      : null;
  const requestedLoaded = requestedId
    ? allQuery.data?.find((event) => event.id === requestedId)
    : undefined;
  const requestedQuery = useTriggerEventQuery(
    triggerId,
    requestedId,
    requestedId !== null && !requestedLoaded && !allQuery.isLoading,
  );
  const requested = requestedLoaded ?? requestedQuery.data;
  const awaitingRequested =
    requestedId !== null &&
    !requested &&
    (allQuery.isLoading || requestedQuery.isLoading);
  const events = useMemo(
    () =>
      Array.from(
        new Map(
          [
            ...(allQuery.data ?? []),
            ...(filteredQuery.data ?? []),
            ...(requestedQuery.data ? [requestedQuery.data] : []),
          ].map((event) => [event.id, event]),
        ).values(),
      ),
    [allQuery.data, filteredQuery.data, requestedQuery.data],
  );
  const selected =
    visible.find((event) => event.id === selectedId) ??
    requested ??
    (awaitingRequested ? null : visible[0]) ??
    null;
  // The open run follows the polled ledger, so the dialog sees the run end.
  const liveRunFor = runFor
    ? (events.find((event) => event.id === runFor.id) ?? runFor)
    : null;
  const loadError = eventsQuery.isError
    ? getAxiosErrorDetail(eventsQuery.error, t("triggers.errors.load"))
    : null;

  const confirmReplay = async () => {
    if (!replayTarget) return;
    try {
      const created = await replay.mutateAsync({
        triggerId,
        eventId: replayTarget.id,
      });
      setSuccessData({ title: t("triggers.replay.done") });
      setFilter("all");
      setSelectedId(created.id);
      setReplayTarget(null);
    } catch (error) {
      setErrorData({
        title: t("triggers.replay.failed"),
        list: [getAxiosErrorDetail(error, t("triggers.errors.unknown"))],
      });
    }
  };

  return (
    <div className="flex h-full min-h-0 w-full flex-col overflow-y-auto md:flex-row md:overflow-hidden">
      <div className="flex shrink-0 flex-col border-b border-border bg-background md:w-96 md:border-b-0 md:border-r">
        <div className="flex flex-col gap-2 border-b border-border px-4 py-3">
          {title}
          <div className="flex min-w-0 items-center justify-between gap-2">
            <span className="truncate text-sm">{trigger.name}</span>
            <TriggerStateBadge state={trigger.state} reason={trigger.reason} />
          </div>
          <p className="text-xs text-muted-foreground">
            <TriggerTransportLabel trigger={trigger} />
          </p>
        </div>
        <div
          role="group"
          aria-label={t("triggers.events.filterLabel")}
          className="flex flex-wrap gap-1 border-b border-border px-3 py-2"
        >
          {TRIGGER_EVENT_FILTERS.map((option) => (
            <button
              key={option}
              type="button"
              aria-pressed={filter === option}
              onClick={() => setFilter(option)}
              className={cn(
                "h-7 rounded-md px-2.5 text-xs font-medium text-muted-foreground transition-colors hover:bg-accent/50 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                filter === option &&
                  "bg-accent text-accent-foreground hover:bg-accent",
              )}
              data-testid={`trigger-events-filter-${option}`}
            >
              {t(`triggers.events.filters.${option}`)}
            </button>
          ))}
        </div>
        <div className="flex flex-col gap-2 p-2 md:min-h-0 md:flex-1 md:overflow-y-auto">
          {eventsQuery.isLoading ? (
            <p className="p-2 text-sm text-muted-foreground" role="status">
              {t("triggers.events.loading")}
            </p>
          ) : (
            visible.length > 0 && (
              <TriggerEventList
                events={visible}
                selectedId={selected?.id ?? null}
                onSelect={(event) => setSelectedId(event.id)}
                maxAttempts={trigger.max_attempts}
                sampleEventId={trigger.sample_event_id ?? null}
              />
            )
          )}
          {loadError && (
            <p className="p-2 text-sm text-destructive" role="alert">
              {loadError}
            </p>
          )}
          {eventsQuery.hasNextPage && (
            <Button
              variant="outline"
              size="sm"
              className="mx-1"
              onClick={() => void eventsQuery.fetchNextPage()}
              loading={eventsQuery.isFetching}
              data-testid="trigger-events-load-more"
            >
              {t("triggers.events.loadOlder")}
            </Button>
          )}
        </div>
      </div>
      <div
        className={cn(
          "p-6 md:min-h-0 md:flex-1 md:overflow-y-auto",
          detailClassName,
        )}
      >
        {awaitingRequested && !eventsQuery.isLoading && (
          <p role="status" className="text-sm text-muted-foreground">
            {t("triggers.events.loading")}
          </p>
        )}
        {selected ? (
          <TriggerEventDetail
            trigger={trigger}
            event={selected}
            events={events}
            onSelect={(event) => {
              if (!visible.some((row) => row.id === event.id)) {
                setFilter("all");
              }
              setSelectedId(event.id);
            }}
            onReplay={setReplayTarget}
            onOpenRun={setRunFor}
            onInspectRun={(event) => {
              if (!event.job_id) return;
              onExit();
              inspectRunOnCanvas(trigger.flow_id, event.job_id);
            }}
            replaying={replay.isPending}
          />
        ) : (
          !awaitingRequested &&
          !eventsQuery.isLoading &&
          !loadError && (
            <TriggerEventsEmpty
              trigger={trigger}
              filtered={filter !== "all"}
              busy={runner.busyId === trigger.id}
              onTest={() => runner.run(trigger, "test")}
            />
          )
        )}
      </div>
      <ReplayConfirmDialog
        open={replayTarget !== null}
        onOpenChange={(open) => {
          if (!open) setReplayTarget(null);
        }}
        onConfirm={() => void confirmReplay()}
        busy={replay.isPending}
      />
      {liveRunFor?.job_id && (
        <TriggerRunDialog
          event={liveRunFor}
          flowName={trigger.flow_name ?? trigger.name}
          onOpenChange={(open) => {
            if (!open) setRunFor(null);
          }}
        />
      )}
      {runner.dialogs}
    </div>
  );
}

export default TriggerEventsPanel;
