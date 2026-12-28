import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import type { CatalogRow } from "../tool-catalog.types";

export function ToolCatalogRow({
  row,
  isUnavailable,
  isWired,
  disabled,
  onOpen,
  onToggle,
  onRemove,
}: {
  row: CatalogRow;
  isUnavailable: boolean;
  isWired: boolean;
  disabled: boolean;
  onOpen: () => void;
  onToggle: (status: boolean) => void;
  onRemove: () => void;
}) {
  const { t } = useTranslation();
  const actionCount = t("toolCatalog.actionCount", {
    count: row.actions.length,
    on: row.actions.filter((action) => action.status).length,
  });

  return (
    <div
      className="flex min-w-0 flex-col gap-1 rounded-md border border-border px-2 py-1.5"
      data-testid={`tool-catalog-row-${row.id}`}
    >
      <div className="flex min-w-0 items-center gap-2">
        <ForwardedIconComponent
          name={row.icon || "Hammer"}
          className="h-4 w-4 shrink-0"
          aria-hidden="true"
        />
        <button
          type="button"
          onClick={onOpen}
          aria-haspopup="dialog"
          className="flex min-w-0 flex-1 flex-col rounded-sm text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <span className="truncate text-sm font-medium" title={row.label}>
            {row.label}
          </span>
          <span
            className="truncate text-xs text-muted-foreground"
            title={actionCount}
          >
            {actionCount}
          </span>
        </button>
        {isUnavailable && (
          <Badge
            variant="errorStatic"
            size="tag"
            className="shrink-0"
            title={t("toolCatalog.unavailableHint")}
          >
            {t("toolCatalog.unavailable")}
            <span className="sr-only">{t("toolCatalog.unavailableHint")}</span>
          </Badge>
        )}
        <Switch
          checked={row.status}
          disabled={disabled || isUnavailable}
          onCheckedChange={onToggle}
          aria-label={t("toolCatalog.enableTool", { label: row.label })}
          className="shrink-0"
          stopPropagation
        />
        <Button
          variant="ghost"
          size="iconSm"
          onClick={onRemove}
          disabled={disabled}
          aria-label={t("toolCatalog.removeTool", { label: row.label })}
          className="shrink-0"
        >
          <ForwardedIconComponent
            name="X"
            className="h-4 w-4"
            aria-hidden="true"
          />
        </Button>
      </div>
      {isWired && (
        <p className="text-xs text-muted-foreground">
          {t("toolCatalog.alreadyWired")}
        </p>
      )}
    </div>
  );
}
