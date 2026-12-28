import { useCallback, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import useFlowStore from "@/stores/flowStore";
import type { APIClassType } from "@/types/api";
import type { InputProps } from "../../types";
import { ActionCopyNotes } from "./components/action-copy-notes";
import { ToolCatalogRow } from "./components/tool-catalog-row";
import { ToolPicker } from "./components/tool-picker";
import { ToolRowDetail } from "./components/tool-row-detail";
import { useActionCopyNotes } from "./hooks/use-action-copy-notes";
import { useAttachTool } from "./hooks/use-attach-tool";
import { useCatalogRows } from "./hooks/use-catalog-rows";
import { useToolCatalogOptions } from "./hooks/use-tool-catalog-options";
import { useWiredTools } from "./hooks/use-wired-tools";
import { ATTACH_NODE_ID_SUFFIX } from "./tool-catalog.constants";
import type { ToolActionRow } from "./tool-catalog.types";

/** The Agent's Tools section: tools attached from the catalog, without canvas nodes. */
export default function ToolCatalogComponent({
  id,
  value,
  handleOnNewValue,
  nodeId = "",
  nodeClass,
  disabled,
  editNode,
  inspectionPanel,
  showParameter = true,
  ariaLabelledBy,
}: InputProps<unknown, { nodeClass: APIClassType }>) {
  const { t } = useTranslation();
  const wiredCopies = useWiredTools(nodeId);
  const wiredTypes = useMemo(
    () => new Set(wiredCopies.map((copy) => copy.componentType)),
    [wiredCopies],
  );
  const { rows, unavailableIds, addRow, updateRow, removeRow } = useCatalogRows(
    value,
    handleOnNewValue,
  );
  const { groups, isLoading } = useToolCatalogOptions(wiredTypes);
  const { attach, pendingType, error, clearError } = useAttachTool({
    agentNodeId: nodeId,
    agentNode: nodeClass,
    onAttached: addRow,
  });
  const { notes, commitActions, turnOffInCopy, dismissNote } =
    useActionCopyNotes({ rows, wiredCopies, updateRow });
  // Same rule as the Language Model dropdown: an open Parameters panel would clip an in-node popover.
  const inspectionPanelVisible = useFlowStore(
    (state) => state.inspectionPanelVisible,
  );
  const [openRowId, setOpenRowId] = useState<string | null>(null);
  const closeDetail = useCallback(() => setOpenRowId(null), []);

  if (!showParameter) return null;

  const openRow = rows.find((row) => row.id === openRowId);
  const notesFor = (rowId: string) =>
    notes.filter((note) => note.sourceId === rowId);

  return (
    <section
      aria-labelledby={ariaLabelledBy}
      className="relative flex w-full min-w-0 flex-col gap-2"
      data-testid={`tool-catalog-${id}`}
    >
      {/* Sits on the field label's row ("Tool Catalog"), like the Tool Mode actions button. */}
      <div className="absolute -top-8 right-0">
        <ToolPicker
          groups={groups}
          isLoading={isLoading}
          pendingType={pendingType}
          error={error}
          disabled={disabled}
          usePortal={
            editNode || inspectionPanel === true || inspectionPanelVisible
          }
          onPick={attach}
          onClose={clearError}
        />
      </div>
      {rows.length === 0 ? (
        <p className="text-xs text-muted-foreground">
          {t("toolCatalog.empty")}
        </p>
      ) : (
        <>
          <ul
            aria-labelledby={ariaLabelledBy}
            className="nowheel flex max-h-[320px] flex-col gap-1 overflow-y-auto"
          >
            {rows.map((row) => (
              <li key={row.id} className="flex min-w-0 flex-col gap-1">
                <ToolCatalogRow
                  row={row}
                  isUnavailable={unavailableIds.has(row.id)}
                  isWired={wiredTypes.has(row.component_type)}
                  disabled={disabled}
                  onOpen={() => setOpenRowId(row.id)}
                  onToggle={(status) => updateRow(row.id, { status })}
                  onRemove={() => removeRow(row.id)}
                />
                <ActionCopyNotes
                  notes={notesFor(row.id)}
                  onTurnOff={turnOffInCopy}
                  onDismiss={dismissNote}
                />
              </li>
            ))}
          </ul>
          <p className="text-xs text-muted-foreground">
            {t("toolsModal.actionOffHelp")}
          </p>
        </>
      )}
      {openRow && (
        <ToolRowDetail
          key={openRow.id}
          row={openRow}
          fieldIdPrefix={`${nodeId}${ATTACH_NODE_ID_SUFFIX}-${openRow.id}`}
          isUnavailable={unavailableIds.has(openRow.id)}
          isWired={wiredTypes.has(openRow.component_type)}
          disabled={disabled}
          notes={notesFor(openRow.id)}
          onClose={closeDetail}
          onCommitActions={(actions: ToolActionRow[]) =>
            commitActions(openRow.id, actions)
          }
          onUpdateRow={updateRow}
          onTurnOff={turnOffInCopy}
          onDismissNote={dismissNote}
        />
      )}
    </section>
  );
}
