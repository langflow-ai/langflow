import { useTranslation } from "react-i18next";
import type {
  TriggerEventRead,
  TriggerRead,
} from "@/controllers/API/queries/triggers";
import { ENABLE_INSPECTION_PANEL } from "@/customization/feature-flags";
import { BlockableButton } from "../BlockableButton";
import { formatDateTime } from "../helpers/format-relative-time";
import {
  availabilityOf,
  blockedReasonKey,
  eventErrorKeyOf,
  parseServerTime,
} from "../helpers/trigger-presentation";
import {
  deliveryErrorOf,
  eventTitleOf,
  inspectRunBlockedKeyOf,
  lineageOf,
  openRunBlockedKeyOf,
} from "./event-helpers";
import TriggerEventSampleBadge from "./TriggerEventSampleBadge";
import TriggerEventStateBadge from "./TriggerEventStateBadge";
import TriggerPayloadTree from "./TriggerPayloadTree";

export interface TriggerEventDetailProps {
  trigger: TriggerRead;
  event: TriggerEventRead;
  events: TriggerEventRead[];
  onSelect: (event: TriggerEventRead) => void;
  onReplay: (event: TriggerEventRead) => void;
  onOpenRun: (event: TriggerEventRead) => void;
  /** Opens the flow with this event's run pinned in the canvas run inspector. */
  onInspectRun: (event: TriggerEventRead) => void;
  replaying: boolean;
}

export function TriggerEventDetail({
  trigger,
  event,
  events,
  onSelect,
  onReplay,
  onOpenRun,
  onInspectRun,
  replaying,
}: TriggerEventDetailProps) {
  const { t, i18n } = useTranslation();
  const time = parseServerTime(event.created_at);
  const errorKey = eventErrorKeyOf(event.error);
  const errorDetail = event.error_detail?.trim();
  const deliveryError = deliveryErrorOf(event);
  const replay = availabilityOf(trigger, "replay");
  const replayBlockedReason =
    event.state === "skipped"
      ? t("triggers.events.skippedCannotReplay")
      : replay?.blockedReason
        ? t(blockedReasonKey(replay.blockedReason))
        : undefined;
  const openRunBlockedKey = openRunBlockedKeyOf(event);
  const inspectRunBlockedKey = inspectRunBlockedKeyOf(event);
  const { parent, replays } = lineageOf(event, events);
  const when = (row: TriggerEventRead) => {
    const at = parseServerTime(row.created_at);
    return at === null ? "" : formatDateTime(at, i18n.language);
  };

  return (
    <section
      aria-label={t("triggers.events.detailLabel")}
      className="flex min-w-0 flex-col gap-6"
      data-testid="trigger-event-detail"
    >
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 flex-col gap-1.5">
          <h3 className="truncate text-base font-semibold">
            {eventTitleOf(event, t).title}
          </h3>
          <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
            {event.id === trigger.sample_event_id && (
              <TriggerEventSampleBadge />
            )}
            {time !== null && (
              <time dateTime={new Date(time).toISOString()}>
                {formatDateTime(time, i18n.language)}
              </time>
            )}
            <span aria-hidden="true">·</span>
            <TriggerEventStateBadge event={event} showLabel />
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          <BlockableButton
            variant="outline"
            size="sm"
            blockedReason={openRunBlockedKey ? t(openRunBlockedKey) : undefined}
            onClick={() => onOpenRun(event)}
            data-testid="trigger-event-open-run"
          >
            {t("triggers.events.openRun")}
          </BlockableButton>
          {/* The run inspector lives in the canvas inspection panel. */}
          {ENABLE_INSPECTION_PANEL && (
            <BlockableButton
              variant="outline"
              size="sm"
              blockedReason={
                inspectRunBlockedKey ? t(inspectRunBlockedKey) : undefined
              }
              tooltip={t("triggers.events.inspectRunHint")}
              onClick={() => onInspectRun(event)}
              data-testid="trigger-event-inspect-run"
            >
              {t("triggers.events.inspectRun")}
            </BlockableButton>
          )}
          {replay && (
            <BlockableButton
              size="sm"
              blockedReason={replayBlockedReason}
              loading={replaying}
              onClick={() => onReplay(event)}
              data-testid="trigger-event-replay"
            >
              {t("triggers.actions.replay")}
            </BlockableButton>
          )}
        </div>
      </header>

      {(errorDetail || errorKey) && (
        <p className="text-sm text-muted-foreground">
          {errorDetail || (errorKey ? t(errorKey) : null)}{" "}
          {event.error && (
            <code className="rounded bg-muted px-1 text-xs">{event.error}</code>
          )}
        </p>
      )}
      {deliveryError && (
        <p
          className="text-sm text-destructive"
          data-testid="trigger-event-delivery-error"
        >
          {t("triggers.events.whatsapp.failed")}. {deliveryError}
        </p>
      )}

      <dl className="grid grid-cols-[8rem_1fr] gap-x-4 gap-y-2 text-sm">
        {event.attempt > 0 && (
          <>
            <dt className="text-muted-foreground">
              {t("triggers.events.attemptsLabel")}
            </dt>
            <dd>
              {t("triggers.events.attemptsValue", {
                attempt: event.attempt,
                max: trigger.max_attempts,
              })}
            </dd>
          </>
        )}
        {event.session_id && (
          <>
            <dt className="text-muted-foreground">
              {t("triggers.events.session")}
            </dt>
            <dd className="break-all font-mono text-xs leading-5">
              {event.session_id}
            </dd>
          </>
        )}
        <dt className="text-muted-foreground">
          {t("triggers.events.dedupeKey")}
        </dt>
        <dd className="break-all font-mono text-xs leading-5">
          {event.dedupe_key}
        </dd>
      </dl>

      <TriggerPayloadTree key={event.id} payload={event.payload} />

      {(event.replay_of_event_id || replays.length > 0) && (
        <div className="flex flex-col gap-2">
          <h4 className="text-sm font-medium">
            {t("triggers.events.lineage")}
          </h4>
          <ol
            className="flex flex-col gap-2 text-sm"
            data-testid="trigger-event-lineage"
          >
            {event.replay_of_event_id && (
              <li className="flex items-center gap-2">
                <span className="text-muted-foreground">
                  {t("triggers.events.replayOf")}
                </span>
                {parent ? (
                  <button
                    type="button"
                    className="underline underline-offset-2"
                    onClick={() => onSelect(parent)}
                  >
                    {when(parent)}
                  </button>
                ) : (
                  <span className="text-muted-foreground">
                    {t("triggers.events.parentNotLoaded")}
                  </span>
                )}
              </li>
            )}
            {replays.map((child) => (
              <li key={child.id} className="flex flex-wrap items-center gap-2">
                <span className="text-muted-foreground">
                  {t("triggers.events.replayAt", { time: when(child) })}
                </span>
                <TriggerEventStateBadge event={child} />
                <button
                  type="button"
                  className="underline underline-offset-2"
                  onClick={() => onSelect(child)}
                >
                  {t("triggers.events.view")}
                </button>
              </li>
            ))}
          </ol>
        </div>
      )}
    </section>
  );
}

export default TriggerEventDetail;
