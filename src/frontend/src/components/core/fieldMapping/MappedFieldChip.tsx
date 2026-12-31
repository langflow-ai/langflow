import { useCallback } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import ShadTooltip from "@/components/common/shadTooltipComponent";
import { useFieldMappingStore } from "@/stores/fieldMappingStore";
import useFlowStore from "@/stores/flowStore";
import { cn } from "@/utils/utils";
import { findMappedEdge } from "./resolve-field-mapping";
import {
  type FieldMappingDetails,
  useFieldMappingDetails,
  useIsCanvasLocked,
} from "./use-field-mapping-details";

/** The tooltip and screen reader note for a mapping that the latest output contradicts. */
export function useSampleWarning(
  details: FieldMappingDetails | null,
): string | null {
  const { t } = useTranslation();
  if (details?.sampleStatus === "missing") {
    return t("fieldMapping.chip.warningMissing");
  }
  if (details?.sampleStatus === "incompatible") {
    return t("fieldMapping.chip.warningIncompatible");
  }
  return null;
}

/**
 * Shows which field of which upstream output an input receives, such as
 * `Webhook · Data · payload.data.from`, and opens the picker to change it.
 */
export default function MappedFieldChip({
  nodeId,
  fieldName,
  className,
}: {
  nodeId: string;
  fieldName: string;
  className?: string;
}) {
  const { t } = useTranslation();
  const edge = useFlowStore(
    useCallback(
      (state) => findMappedEdge(state.edges, nodeId, fieldName),
      [nodeId, fieldName],
    ),
  );
  const details = useFieldMappingDetails(edge);
  const warning = useSampleWarning(details);
  const isLocked = useIsCanvasLocked();
  const openFieldMapping = useFieldMappingStore(
    (state) => state.openFieldMapping,
  );

  if (!edge || !details) return null;

  const description = t("fieldMapping.chip.description", {
    path: details.displayPath,
    output: details.outputLabel,
    source: details.sourceName,
  });

  return (
    <ShadTooltip
      content={
        <div className="flex flex-col gap-1">
          <span>{description}</span>
          {warning && <span>{warning}</span>}
        </div>
      }
      side="top"
      ariaDescribedBy={undefined}
    >
      <button
        type="button"
        disabled={isLocked}
        onClick={() => openFieldMapping({ mode: "edit", edgeId: edge.id })}
        aria-label={
          isLocked
            ? [description, warning].filter(Boolean).join(" ")
            : t("fieldMapping.chip.editLabel", {
                description: [description, warning].filter(Boolean).join(" "),
              })
        }
        className={cn(
          "noflow nopan nodelete nodrag inline-flex min-w-0 max-w-full items-center gap-1 rounded-md border bg-muted px-1.5 py-0.5 text-left text-xs text-foreground transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:cursor-default disabled:hover:bg-muted",
          warning && "border-accent-amber-foreground",
          className,
        )}
        data-testid={`field-mapping-chip-${fieldName}`}
        data-warning={details.sampleStatus}
      >
        <ForwardedIconComponent
          name="Braces"
          className="h-3 w-3 shrink-0 text-muted-foreground"
        />
        <span className="shrink truncate text-muted-foreground">
          {details.sourceName} · {details.outputLabel}
        </span>
        <code className="min-w-0 truncate font-mono">
          {details.displayPath}
        </code>
        {warning && (
          <ForwardedIconComponent
            name="TriangleAlert"
            className="h-3 w-3 shrink-0 text-accent-amber-foreground"
          />
        )}
      </button>
    </ShadTooltip>
  );
}
