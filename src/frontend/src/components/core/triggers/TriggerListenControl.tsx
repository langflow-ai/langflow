import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Button } from "@/components/ui/button";
import {
  type TriggerCaptureRead,
  type TriggerCaptureState,
  type TriggerRead,
  useCancelTriggerCaptureMutation,
  useStartTriggerCaptureMutation,
} from "@/controllers/API/queries/triggers";
import useAlertStore from "@/stores/alertStore";
import { useTriggerInspectorStore } from "@/stores/triggerInspectorStore";
import { cn } from "@/utils/utils";
import { BlockableButton } from "./BlockableButton";
import {
  captureEndReasonOf,
  captureMinutesOf,
  captureStateOf,
  formatCountdown,
  isCaptureStranded,
  isRecentCaptureOutcome,
} from "./helpers/trigger-capture";
import {
  lastErrorText,
  listenRefusalText,
  triggerRefusalText,
} from "./helpers/trigger-error-text";
import {
  availabilityOf,
  blockedReasonKey,
  listensForSample,
  parseServerTime,
  reasonKey,
  sourceKeyOf,
} from "./helpers/trigger-presentation";

/** The listening window's icon, distinct from the synthetic test's "Send". */
const LISTEN_ICON = "Radio";

export interface TriggerListenControlProps {
  trigger: TriggerRead;
  /**
   * `full` is the node body: status, countdown, outcome and buttons.
   * `button` is only Listen or Stop listening, for the badge popover beside
   * Send test event.
   */
  layout?: "full" | "button";
}

/**
 * Listen for one real event while building a flow. The first event the
 * trigger runs in the window becomes its sample; the tab that started
 * listening then opens it in the events drawer.
 *
 * Rendered only for triggers that can listen: a schedule never receives a
 * provider event, so the server offers neither listen nor stop_listening.
 */
export function TriggerListenControl({
  trigger,
  layout = "full",
}: TriggerListenControlProps) {
  const listen = availabilityOf(trigger, "listen");
  const stop = availabilityOf(trigger, "stop_listening");
  if (!listen && !stop) return null;
  return <TriggerListenControlBody trigger={trigger} layout={layout} />;
}

/** Wall-clock time, ticking each second while `ticking` is set. */
function useNow(ticking: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!ticking) return;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [ticking]);
  return now;
}

function TriggerListenControlBody({
  trigger,
  layout,
}: Required<TriggerListenControlProps>) {
  const { t } = useTranslation();
  const setErrorData = useAlertStore((state) => state.setErrorData);
  const markCaptureStarted = useTriggerInspectorStore(
    (state) => state.markCaptureStarted,
  );
  const openInspector = useTriggerInspectorStore((state) => state.open);
  const start = useStartTriggerCaptureMutation({
    onStarted: (capture) => markCaptureStarted(capture.id),
  });
  const cancel = useCancelTriggerCaptureMutation();

  const capture = trigger.capture ?? null;
  const now = useNow(capture?.state === "listening");
  // A window still open on a trigger that left `active` reads as the failure
  // the maintenance pass will record, with the trigger's reason.
  const stranded = isCaptureStranded(trigger, now);
  const state = capture
    ? stranded
      ? "failed"
      : captureStateOf(capture, now)
    : null;
  const endReason = (stranded ? trigger.reason : capture?.end_reason) ?? null;
  const listening = state === "listening";
  // The window this mount saw listening. Its outcome stays however long ago it
  // ended; any other ended window shows only while its outcome is recent.
  const captureId = capture?.id ?? null;
  const [watchedId, setWatchedId] = useState<string | null>(null);
  useEffect(() => {
    if (listening && captureId) setWatchedId(captureId);
  }, [listening, captureId]);
  const shownState =
    listening ||
    (capture &&
      (watchedId === capture.id || isRecentCaptureOutcome(capture, now)))
      ? state
      : null;
  const listen = availabilityOf(trigger, "listen");
  const stop = availabilityOf(trigger, "stop_listening");
  const provider = t(sourceKeyOf(trigger));

  const onListen = async () => {
    try {
      await start.mutateAsync(trigger.id);
    } catch (error) {
      setErrorData({
        title: t("triggers.alerts.listenFailed", { name: trigger.name }),
        list: [listenRefusalText(error, t)],
      });
    }
  };

  const onStop = async () => {
    try {
      await cancel.mutateAsync(trigger.id);
    } catch (error) {
      setErrorData({
        title: t("triggers.alerts.stopListeningFailed", {
          name: trigger.name,
        }),
        list: [triggerRefusalText(error, t)],
      });
    }
  };

  const testIds =
    layout === "button"
      ? { listen: "trigger-node-listen", stop: "trigger-node-stop-listening" }
      : { listen: "trigger-listen-start", stop: "trigger-listen-stop" };

  // The server's answer picks the button. The browser's clock only drives the
  // countdown and the status text, so a clock that runs ahead of the server
  // never hides Stop listening while the window is still open.
  const action = stop ? (
    <BlockableButton
      size="sm"
      variant="outline"
      blockedReason={
        stop.blockedReason ? t(blockedReasonKey(stop.blockedReason)) : null
      }
      loading={cancel.isPending}
      onClick={() => void onStop()}
      data-testid={testIds.stop}
    >
      <ForwardedIconComponent
        name="CircleStop"
        aria-hidden="true"
        className="h-4 w-4"
      />
      {t("triggers.actions.stop_listening")}
    </BlockableButton>
  ) : listen ? (
    <BlockableButton
      size="sm"
      variant="outline"
      tooltip={
        listensForSample(trigger)
          ? t("triggers.actions.listenSampleTooltip", { provider })
          : t("triggers.actions.listenTooltip", { provider })
      }
      blockedReason={
        listen.blockedReason ? t(blockedReasonKey(listen.blockedReason)) : null
      }
      loading={start.isPending}
      onClick={() => void onListen()}
      data-testid={testIds.listen}
    >
      <ForwardedIconComponent
        name={LISTEN_ICON}
        aria-hidden="true"
        className="h-4 w-4"
      />
      {t("triggers.actions.listen")}
    </BlockableButton>
  ) : null;

  if (layout === "button") return action;

  // A stored error can repeat the reason's words; say each sentence once.
  const lines =
    capture && shownState
      ? Array.from(
          new Set(statusLines(trigger, capture, shownState, endReason, t)),
        )
      : [];
  const expires = capture ? parseServerTime(capture.expires_at) : null;
  const sampleEventId = trigger.sample_event_id;

  return (
    <div
      className={cn(
        "flex flex-col",
        listening && "rounded-md border border-border bg-muted/40 p-2",
      )}
      data-testid="trigger-listen"
      data-state={shownState ?? "idle"}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="flex min-w-0 items-start gap-1.5">
          {listening && (
            <ForwardedIconComponent
              name={LISTEN_ICON}
              aria-hidden="true"
              className="mt-0.5 h-4 w-4 shrink-0 text-accent-emerald-foreground motion-safe:animate-pulse"
            />
          )}
          {/* Always mounted, so each change of state is announced once. The
              countdown sits outside it: a ticking clock would be read aloud
              every second. */}
          <div
            aria-live="polite"
            aria-atomic="true"
            className="flex min-w-0 flex-col gap-1 text-xs text-muted-foreground"
            data-testid="trigger-listen-status"
          >
            {lines.map((line, index) => (
              <p
                key={line}
                className={cn(
                  index === 0 && "text-foreground",
                  index === 0 && listening && "text-sm font-medium",
                )}
              >
                {line}
              </p>
            ))}
          </div>
        </div>
        {listening && expires !== null && (
          <span
            role="timer"
            className="shrink-0 text-xs tabular-nums text-muted-foreground"
            data-testid="trigger-listen-countdown"
          >
            {t("triggers.listen.stopsIn", {
              time: formatCountdown(expires - now),
            })}
          </span>
        )}
      </div>
      {(action || (!listening && sampleEventId)) && (
        <div className={cn("flex flex-wrap gap-2", lines.length > 0 && "mt-2")}>
          {action}
          {!listening && sampleEventId && (
            <Button
              size="sm"
              variant="ghost"
              ignoreTitleCase
              onClick={() => openInspector(trigger.id, sampleEventId)}
              data-testid="trigger-listen-view-sample"
            >
              {t("triggers.listen.viewSample")}
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

type Translate = ReturnType<typeof useTranslation>["t"];

/**
 * What the window is doing, or how it ended, one sentence per line.
 * `endReason` is the capture's `end_reason`, or the trigger's reason for a
 * window that a trigger left `active` under.
 */
function statusLines(
  trigger: TriggerRead,
  capture: TriggerCaptureRead,
  state: TriggerCaptureState,
  endReason: string | null,
  t: Translate,
): string[] {
  const provider = t(sourceKeyOf(trigger));
  switch (state) {
    case "listening":
      return [
        t("triggers.listen.listening"),
        t(`triggers.listen.mode.${capture.mode}`),
        // Not an end: the window stays open and catches up once a listener runs.
        ...(trigger.reason === "listener_unavailable"
          ? [t("triggers.reason.listener_unavailable")]
          : []),
      ];
    case "captured":
      return [
        t("triggers.listen.captured", { provider }),
        t(`triggers.listen.ran.${capture.mode}`),
      ];
    case "canceled":
      return [t("triggers.listen.stopped")];
    case "timed_out":
      return [
        t("triggers.listen.timedOut", {
          count: captureMinutesOf(capture),
          provider,
        }),
      ];
    case "failed": {
      const reason = captureEndReasonOf({ end_reason: endReason });
      // The stored error is the trigger's latest. It explains this window
      // only while the trigger still has the reason the window ended with.
      const lastError =
        endReason !== null && endReason === trigger.reason
          ? lastErrorText(trigger, t)
          : null;
      return [
        t("triggers.listen.stopped"),
        t(reason ? reasonKey({ reason }) : "triggers.listen.failed"),
        ...(lastError ? [lastError] : []),
      ];
    }
  }
}

export default TriggerListenControl;
