import { isEqual } from "lodash";
import { useCallback, useMemo } from "react";
import {
  getActionsSwitchedOff,
  getCatalogCopy,
} from "../helpers/action-copies";
import { parseActions } from "../helpers/parsing";
import { TOOLS_METADATA_FIELD } from "../tool-catalog.constants";
import type {
  ActionCopyNote,
  CatalogRow,
  ToolActionRow,
  ToolCopy,
  UpdateCatalogRow,
} from "../tool-catalog.types";
import { useCopyNotes } from "./use-copy-notes";
import { useUpdateNodeField } from "./use-update-node-field";

/**
 * Agent side: saves a catalog row's action changes and notes every other copy
 * of the same component on this Agent (row or wired node) where an action
 * just switched off is still on.
 */
export function useActionCopyNotes({
  rows,
  wiredCopies,
  updateRow,
}: {
  rows: CatalogRow[];
  wiredCopies: ToolCopy[];
  updateRow: UpdateCatalogRow;
}) {
  const updateNodeField = useUpdateNodeField();
  const copies = useMemo(
    () => [...rows.map((row) => getCatalogCopy(row)), ...wiredCopies],
    [rows, wiredCopies],
  );
  const { notes, recordActionChanges, dismissNote } = useCopyNotes(copies);

  const commitActions = useCallback(
    (rowId: string, nextActions: ToolActionRow[]) => {
      const row = rows.find((r) => r.id === rowId);
      // The Actions table also saves when nothing changed; skip that write.
      if (!row || isEqual(row.actions, nextActions)) return;
      recordActionChanges(rowId, row.component_type, row.actions, nextActions);
      updateRow(rowId, { actions: nextActions });
    },
    [rows, recordActionChanges, updateRow],
  );

  const turnOffInCopy = useCallback(
    (note: ActionCopyNote) => {
      if (note.copy.kind === "catalog") {
        updateRow(note.copy.id, (latest) => ({
          actions: getActionsSwitchedOff(latest.actions, note.tag),
        }));
        return;
      }
      updateNodeField(note.copy.id, TOOLS_METADATA_FIELD, (value) =>
        getActionsSwitchedOff(parseActions(value), note.tag),
      );
    },
    [updateRow, updateNodeField],
  );

  return { notes, commitActions, turnOffInCopy, dismissNote };
}
