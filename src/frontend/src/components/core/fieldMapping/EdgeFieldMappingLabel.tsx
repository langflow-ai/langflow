import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import ShadTooltip from "@/components/common/shadTooltipComponent";
import { useFieldMappingStore } from "@/stores/fieldMappingStore";
import { shortenFieldPath } from "@/utils/field-mapping";
import { cn } from "@/utils/utils";
import { useSampleWarning } from "./MappedFieldChip";
import type { FieldMappingDetails } from "./use-field-mapping-details";

/**
 * The label drawn on a mapped edge: the path, shortened, with the full path
 * in a tooltip. It opens the picker unless the canvas is locked.
 */
export default function EdgeFieldMappingLabel({
  edgeId,
  details,
  isLocked,
  x,
  y,
}: {
  edgeId: string;
  details: FieldMappingDetails;
  isLocked: boolean;
  x: number;
  y: number;
}) {
  const { t } = useTranslation();
  const warning = useSampleWarning(details);
  const openFieldMapping = useFieldMappingStore(
    (state) => state.openFieldMapping,
  );
  const description = t("fieldMapping.chip.description", {
    path: details.displayPath,
    output: details.outputLabel,
    source: details.sourceName,
  });

  return (
    <div
      className="nodrag nopan pointer-events-auto absolute"
      style={{ transform: `translate(-50%, -50%) translate(${x}px, ${y}px)` }}
      data-testid="edge-field-mapping-label"
    >
      <ShadTooltip
        content={
          <div className="flex flex-col gap-1">
            <code className="font-mono">{details.displayPath}</code>
            {warning && <span>{warning}</span>}
          </div>
        }
        side="top"
        ariaDescribedBy={undefined}
      >
        <button
          type="button"
          disabled={isLocked}
          onClick={() => openFieldMapping({ mode: "edit", edgeId })}
          aria-label={
            isLocked
              ? [description, warning].filter(Boolean).join(" ")
              : t("fieldMapping.chip.editLabel", {
                  description: [description, warning].filter(Boolean).join(" "),
                })
          }
          className={cn(
            "flex max-w-40 items-center gap-1 rounded-md border bg-background px-1.5 py-0.5 font-mono text-[11px] text-foreground shadow-sm hover:bg-accent focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:cursor-default disabled:hover:bg-background",
            warning && "border-accent-amber-foreground",
          )}
          data-testid="edge-field-mapping-label-button"
        >
          <span className="truncate">
            {shortenFieldPath(details.mapping.path)}
          </span>
          {warning && (
            <ForwardedIconComponent
              name="TriangleAlert"
              className="h-3 w-3 shrink-0 text-accent-amber-foreground"
            />
          )}
        </button>
      </ShadTooltip>
    </div>
  );
}
