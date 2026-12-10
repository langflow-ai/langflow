import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import ShadTooltip from "@/components/common/shadTooltipComponent";
import { useFieldMappingStore } from "@/stores/fieldMappingStore";
import { cn } from "@/utils/utils";

/**
 * Opens the field picker for a text, number, or true or false field that has
 * no handle, so it can receive one field of another component's JSON or Table
 * output.
 */
export default function MapFieldButton({
  nodeId,
  fieldName,
  fieldLabel,
  className,
}: {
  nodeId: string;
  fieldName: string;
  fieldLabel: string;
  className?: string;
}) {
  const { t } = useTranslation();
  const openFieldMapping = useFieldMappingStore(
    (state) => state.openFieldMapping,
  );

  return (
    <ShadTooltip content={t("fieldMapping.mapFieldAction.tooltip")} side="top">
      <button
        type="button"
        onClick={() => openFieldMapping({ mode: "field", nodeId, fieldName })}
        aria-label={t("fieldMapping.mapFieldAction.label", {
          field: fieldLabel,
        })}
        className={cn(
          "noflow nopan nodelete nodrag ml-1 inline-flex h-5 w-5 shrink-0 items-center justify-center rounded text-muted-foreground transition-colors hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
          className,
        )}
        data-testid={`field-mapping-map-${fieldName}`}
      >
        <ForwardedIconComponent name="Braces" className="h-3.5 w-3.5" />
      </button>
    </ShadTooltip>
  );
}
