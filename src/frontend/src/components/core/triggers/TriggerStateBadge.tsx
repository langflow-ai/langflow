import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import ShadTooltip from "@/components/common/shadTooltipComponent";
import { Badge } from "@/components/ui/badge";
import type {
  TriggerRead,
  TriggerState,
} from "@/controllers/API/queries/triggers";
import { cn } from "@/utils/utils";
import {
  badgeLabelKey,
  badgeStateOf,
  TRIGGER_BADGE_STYLE,
} from "./helpers/trigger-presentation";

export interface TriggerStateBadgeProps {
  state: TriggerState;
  reason?: TriggerRead["reason"];
  className?: string;
  /** Show the icon alone; the label becomes its tooltip and screen-reader text. */
  iconOnly?: boolean;
}

/** The trigger's state as an icon plus text, never color alone. */
export function TriggerStateBadge({
  state,
  reason,
  className,
  iconOnly = false,
}: TriggerStateBadgeProps) {
  const { t } = useTranslation();
  const badgeState = badgeStateOf(state, reason);
  const style = TRIGGER_BADGE_STYLE[badgeState];
  const label = t(badgeLabelKey(badgeState));
  const badge = (
    <Badge
      variant="outline"
      size="xq"
      className={cn(
        "w-fit gap-1 whitespace-nowrap",
        iconOnly && "w-6 justify-center px-0",
        style.className,
        className,
      )}
      data-testid="trigger-state-badge"
      data-state={state}
    >
      <ForwardedIconComponent
        name={style.icon}
        aria-hidden="true"
        className={cn(
          "h-3 w-3 shrink-0",
          iconOnly && "h-3.5 w-3.5",
          badgeState === "pending" && "motion-safe:animate-spin",
        )}
      />
      <span className={iconOnly ? "sr-only" : undefined}>{label}</span>
    </Badge>
  );
  return iconOnly ? (
    <ShadTooltip content={label} ariaDescribedBy={undefined}>
      {badge}
    </ShadTooltip>
  ) : (
    badge
  );
}

export default TriggerStateBadge;
