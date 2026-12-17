import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import ShadTooltip from "@/components/common/shadTooltipComponent";
import type { TriggerEventRead } from "@/controllers/API/queries/triggers";
import { cn } from "@/utils/utils";
import {
  eventDisplayStateOf,
  type TriggerEventDisplayState,
} from "../helpers/trigger-presentation";

const STYLE: Record<
  TriggerEventDisplayState,
  { icon: string; className: string }
> = {
  queued: { icon: "Clock", className: "text-muted-foreground" },
  submitted: { icon: "Send", className: "text-accent-indigo-foreground" },
  completed: {
    icon: "CircleCheck",
    className: "text-accent-emerald-foreground",
  },
  skipped: { icon: "SkipForward", className: "text-muted-foreground" },
  failed: { icon: "CircleX", className: "text-error-foreground" },
  dead: { icon: "Archive", className: "text-error-foreground" },
};

/**
 * The event's status as a colored icon. Lists show the icon alone, with the
 * label as its tooltip and screen-reader text; `showLabel` writes it beside.
 */
export function TriggerEventStateBadge({
  event,
  showLabel = false,
}: {
  event: Pick<TriggerEventRead, "state" | "job_id">;
  showLabel?: boolean;
}) {
  const { t } = useTranslation();
  const state = eventDisplayStateOf(event);
  const style = STYLE[state];
  const label = t(
    event.job_id
      ? "triggers.events.flowStatus"
      : "triggers.events.processingStatus",
    { status: t(`triggers.events.state.${state}`) },
  );
  const badge = (
    <span
      className="inline-flex shrink-0 items-center gap-1.5"
      data-testid="trigger-event-state"
      data-state={event.state}
    >
      <ForwardedIconComponent
        name={style.icon}
        aria-hidden="true"
        className={cn("h-4 w-4 shrink-0", style.className)}
      />
      <span className={showLabel ? undefined : "sr-only"}>{label}</span>
    </span>
  );
  return showLabel ? (
    badge
  ) : (
    <ShadTooltip content={label} ariaDescribedBy={undefined}>
      {badge}
    </ShadTooltip>
  );
}

export default TriggerEventStateBadge;
