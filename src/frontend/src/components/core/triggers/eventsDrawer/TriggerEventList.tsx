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
import TriggerEventStateBadge from "./TriggerEventStateBadge";

export interface TriggerEventListProps {
  events: TriggerEventRead[];
  selectedId: string | null;
  onSelect: (event: TriggerEventRead) => void;
  maxAttempts: number;
}

/** Ledger rows, newest first. Each row is one button; the selected one is current. */
export function TriggerEventList({
  events,
  selectedId,
  onSelect,
  maxAttempts,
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
                "flex w-full flex-col gap-1.5 rounded-md px-3 py-2 text-left text-sm transition-colors hover:bg-accent/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                selected && "bg-accent text-accent-foreground hover:bg-accent",
              )}
              data-testid={`trigger-event-${event.id}`}
            >
              <span className="flex w-full items-baseline justify-between gap-2">
                <span className="truncate font-medium">{title}</span>
                {time !== null && (
                  <time
                    className="shrink-0 text-xs text-muted-foreground"
                    dateTime={new Date(time).toISOString()}
                  >
                    {formatDateTime(time, i18n.language)}
                  </time>
                )}
              </span>
              <span className="flex flex-wrap items-center gap-2">
                <TriggerEventStateBadge event={event} />
                {origin !== "event" && !namesOrigin && (
                  <Badge variant="outline" size="tag">
                    {t(`triggers.events.tag.${origin}`)}
                  </Badge>
                )}
                {event.attempt > 0 && (
                  <span className="text-xs text-muted-foreground">
                    {t("triggers.events.attempts", {
                      attempt: event.attempt,
                      max: maxAttempts,
                    })}
                  </span>
                )}
              </span>
            </button>
          </li>
        );
      })}
    </ul>
  );
}

export default TriggerEventList;
