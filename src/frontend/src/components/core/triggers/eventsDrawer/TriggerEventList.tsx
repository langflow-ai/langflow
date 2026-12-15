import { useTranslation } from "react-i18next";
import { Badge } from "@/components/ui/badge";
import type { TriggerEventRead } from "@/controllers/API/queries/triggers";
import { cn } from "@/utils/utils";
import { formatDateTime } from "../helpers/format-relative-time";
import {
  eventOriginOf,
  parseServerTime,
} from "../helpers/trigger-presentation";
import { eventTitleOf } from "./event-helpers";
import TriggerEventSampleBadge from "./TriggerEventSampleBadge";
import TriggerEventStateBadge from "./TriggerEventStateBadge";

export interface TriggerEventListProps {
  events: TriggerEventRead[];
  selectedId: string | null;
  onSelect: (event: TriggerEventRead) => void;
  maxAttempts: number;
  /** The trigger's captured sample, tagged so it stands apart from synthetic tests. */
  sampleEventId?: string | null;
}

/** Ledger rows, newest first. Each row is one button; the selected one is current. */
export function TriggerEventList({
  events,
  selectedId,
  onSelect,
  maxAttempts,
  sampleEventId = null,
}: TriggerEventListProps) {
  const { t, i18n } = useTranslation();
  return (
    <ul
      aria-label={t("triggers.events.listLabel")}
      className="flex flex-col gap-1"
    >
      {events.map((event) => {
        const origin = eventOriginOf(event);
        const time = parseServerTime(event.created_at);
        const { title, namesOrigin } = eventTitleOf(event, t);
        const selected = event.id === selectedId;
        return (
          <li key={event.id}>
            <button
              type="button"
              aria-current={selected ? "true" : undefined}
              onClick={() => onSelect(event)}
              className={cn(
                "flex w-full flex-col gap-1 rounded-md px-3 py-2.5 text-left text-sm transition-colors hover:bg-accent/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                selected && "bg-accent text-accent-foreground hover:bg-accent",
              )}
              data-testid={`trigger-event-${event.id}`}
            >
              <span className="flex w-full flex-wrap items-center gap-2">
                <TriggerEventStateBadge event={event} />
                <span className="min-w-0 truncate font-medium">{title}</span>
                {origin !== "event" && !namesOrigin && (
                  <Badge
                    variant="outline"
                    size="tag"
                    className="whitespace-nowrap"
                  >
                    {t(`triggers.events.tag.${origin}`)}
                  </Badge>
                )}
                {event.id === sampleEventId && <TriggerEventSampleBadge />}
                {time !== null && (
                  <time
                    className="ml-auto shrink-0 text-xs text-muted-foreground"
                    dateTime={new Date(time).toISOString()}
                  >
                    {formatDateTime(time, i18n.language)}
                  </time>
                )}
              </span>
              {event.attempt > 0 && (
                <span className="pl-6 text-xs text-muted-foreground">
                  {t("triggers.events.attempts", {
                    attempt: event.attempt,
                    max: maxAttempts,
                  })}
                </span>
              )}
            </button>
          </li>
        );
      })}
    </ul>
  );
}

export default TriggerEventList;
