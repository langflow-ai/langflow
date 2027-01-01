import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Badge } from "@/components/ui/badge";

/** The real event a listening window captured, as opposed to a synthetic test. */
export default function TriggerEventSampleBadge() {
  const { t } = useTranslation();
  return (
    <Badge
      variant="outline"
      size="tag"
      className="w-fit gap-1"
      data-testid="trigger-event-sample"
    >
      <ForwardedIconComponent
        name="Radio"
        aria-hidden="true"
        className="h-3 w-3"
      />
      {t("triggers.events.sample")}
    </Badge>
  );
}
