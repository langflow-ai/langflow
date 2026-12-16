import { cloneDeep } from "lodash";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Input } from "@/components/ui/input";
import { SidebarProvider } from "@/components/ui/sidebar";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import BaseModal from "@/modals/baseModal";
import ToolsTable from "@/modals/toolsModal/components/toolsTable";
import { useToolSettings } from "../hooks/use-tool-settings";
import type {
  ActionCopyNote,
  CatalogRow,
  ToolActionRow,
  UpdateCatalogRow,
} from "../tool-catalog.types";
import { ActionCopyNotes } from "./action-copy-notes";
import { ToolSettingsForm } from "./tool-settings-form";

type DetailTab = "actions" | "settings";

export function ToolRowDetail({
  row,
  fieldIdPrefix,
  isUnavailable,
  isWired,
  disabled,
  notes,
  onClose,
  onCommitActions,
  onUpdateRow,
  onTurnOff,
  onDismissNote,
}: {
  row: CatalogRow;
  fieldIdPrefix: string;
  isUnavailable: boolean;
  isWired: boolean;
  disabled: boolean;
  notes: ActionCopyNote[];
  onClose: () => void;
  onCommitActions: (actions: ToolActionRow[]) => void;
  onUpdateRow: UpdateCatalogRow;
  onTurnOff: (note: ActionCopyNote) => void;
  onDismissNote: (note: ActionCopyNote) => void;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(true);
  const [tab, setTab] = useState<DetailTab>("actions");
  const [label, setLabel] = useState(row.label);
  const [actionsDraft, setActionsDraft] = useState(() =>
    cloneDeep(row.actions),
  );
  const settings = useToolSettings(row, onUpdateRow);
  const labelInputId = `${fieldIdPrefix}-label`;
  const searchableId = `${fieldIdPrefix}-searchable`;

  const commitLabel = () => {
    const next = label.trim() || row.display_name;
    setLabel(next);
    if (next !== row.label) onUpdateRow(row.id, { label: next });
  };

  const handleOpenChange = (next: boolean) => {
    if (!next) commitLabel();
    setOpen(next);
  };

  // The Actions table saves in its own effect when `open` turns false; child
  // effects run first, so unmounting here never drops that save.
  useEffect(() => {
    if (!open) onClose();
  }, [open, onClose]);

  return (
    <BaseModal
      open={open}
      setOpen={handleOpenChange}
      size="templates"
      className="flex flex-col gap-0 p-0"
    >
      <BaseModal.Header
        description={row.display_name}
        className="min-w-0 border-b border-border py-3 pl-4 pr-12"
        titleClassName="min-w-0 gap-2"
      >
        <ForwardedIconComponent
          name={row.icon || "Hammer"}
          className="h-5 w-5 shrink-0"
          aria-hidden="true"
        />
        <span className="truncate" title={row.label}>
          {row.label}
        </span>
      </BaseModal.Header>
      <BaseModal.Content overflowHidden className="flex flex-col gap-3 p-4">
        <div className="flex flex-col gap-1">
          <label htmlFor={labelInputId} className="text-sm font-medium">
            {t("toolCatalog.label")}
          </label>
          <Input
            id={labelInputId}
            value={label}
            disabled={disabled}
            onChange={(event) => setLabel(event.target.value)}
            onBlur={commitLabel}
            onKeyDown={(event) => {
              if (event.key === "Enter") commitLabel();
            }}
            data-testid="tool-catalog-label-input"
          />
          <p className="text-xs text-muted-foreground">
            {isWired
              ? t("toolCatalog.alreadyWiredPrompt")
              : t("toolCatalog.labelHint")}
          </p>
        </div>
        <div className="flex items-start gap-3">
          <div className="flex min-w-0 flex-1 flex-col gap-1">
            <label htmlFor={searchableId} className="text-sm font-medium">
              {t("toolCatalog.searchable")}
            </label>
            <p
              id={`${searchableId}-hint`}
              className="text-xs text-muted-foreground"
            >
              {t("toolCatalog.searchableHint")}
            </p>
          </div>
          <Switch
            id={searchableId}
            checked={row.searchable !== false}
            disabled={disabled}
            onCheckedChange={(searchable) =>
              onUpdateRow(row.id, { searchable })
            }
            aria-describedby={`${searchableId}-hint`}
            className="shrink-0"
            data-testid="tool-catalog-searchable-switch"
          />
        </div>
        {isUnavailable && (
          <p role="status" className="text-sm text-destructive">
            {t("toolCatalog.unavailableHint")}
          </p>
        )}
        <ActionCopyNotes
          notes={notes}
          onTurnOff={onTurnOff}
          onDismiss={onDismissNote}
        />
        <Tabs
          value={tab}
          onValueChange={(value) => setTab(value as DetailTab)}
          className="flex min-h-0 flex-1 flex-col"
        >
          <TabsList className="justify-start border-b border-border">
            <TabsTrigger value="actions">
              {t("toolCatalog.tabActions")}
            </TabsTrigger>
            <TabsTrigger value="settings">
              {t("toolCatalog.tabSettings")}
            </TabsTrigger>
          </TabsList>
          {/* Mounted while hidden: the table saves its edits when `open` turns false. */}
          <TabsContent
            value="actions"
            forceMount
            className="min-h-0 flex-1 data-[state=inactive]:hidden"
          >
            <div className="flex h-full min-h-[280px]">
              <SidebarProvider width="20rem" defaultOpen={false}>
                <ToolsTable
                  rows={row.actions}
                  data={actionsDraft}
                  setData={setActionsDraft}
                  isAction={false}
                  placeholder=""
                  open={open && tab === "actions"}
                  handleOnNewValue={(changes) =>
                    onCommitActions(changes.value as ToolActionRow[])
                  }
                />
              </SidebarProvider>
            </div>
          </TabsContent>
          <TabsContent
            value="settings"
            className="min-h-0 flex-1 overflow-auto"
          >
            {settings.nodeClass ? (
              <ToolSettingsForm
                fieldIdPrefix={fieldIdPrefix}
                nodeClass={settings.nodeClass}
                basicFields={settings.basicFields}
                advancedFields={settings.advancedFields}
                disabled={disabled}
                onChange={settings.handleSettingChange}
              />
            ) : (
              <p role="status" className="text-sm text-muted-foreground">
                {isUnavailable
                  ? t("toolCatalog.unavailableHint")
                  : t("toolCatalog.loadingSettings")}
              </p>
            )}
          </TabsContent>
        </Tabs>
      </BaseModal.Content>
    </BaseModal>
  );
}
