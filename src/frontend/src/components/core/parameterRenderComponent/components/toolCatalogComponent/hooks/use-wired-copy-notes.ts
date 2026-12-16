import { useCallback, useMemo } from "react";
import { useShallow } from "zustand/react/shallow";
import useFlowStore from "@/stores/flowStore";
import {
  getActionsSwitchedOff,
  getCatalogCopy,
} from "../helpers/action-copies";
import { parseActions, parseCatalogRows } from "../helpers/parsing";
import {
  AGENT_TOOLS_FIELD,
  TOOL_CATALOG_FIELD,
} from "../tool-catalog.constants";
import type { ActionCopyNote } from "../tool-catalog.types";
import { useCopyNotes } from "./use-copy-notes";
import { useUpdateNodeField } from "./use-update-node-field";

/**
 * Wired-node side: when an action is switched off in a Tool Mode node's own
 * Actions table, notes each catalog row of the same component, on an Agent
 * this node is wired into, that still has the action on.
 */
export function useWiredCopyNotes(nodeId: string | undefined) {
  const updateNodeField = useUpdateNodeField();
  const componentType = useFlowStore(
    (state) => state.nodes.find((node) => node.id === nodeId)?.data?.type,
  );
  const agentIds = useFlowStore(
    useShallow((state) =>
      state.edges
        .filter(
          (edge) =>
            edge.source === nodeId &&
            edge.data?.targetHandle?.fieldName === AGENT_TOOLS_FIELD,
        )
        .map((edge) => edge.target),
    ),
  );
  const catalogValues = useFlowStore(
    useShallow((state) =>
      agentIds.map(
        (id) =>
          state.nodes.find((node) => node.id === id)?.data?.node?.template?.[
            TOOL_CATALOG_FIELD
          ]?.value,
      ),
    ),
  );

  const copies = useMemo(
    () =>
      agentIds.flatMap((agentId, index) =>
        parseCatalogRows(catalogValues[index]).map((row) =>
          getCatalogCopy(row, agentId),
        ),
      ),
    [agentIds, catalogValues],
  );
  const { notes, recordActionChanges, dismissNote } = useCopyNotes(copies);

  const recordUntick = useCallback(
    (previous: unknown, next: unknown) => {
      if (!nodeId || typeof componentType !== "string") return;
      recordActionChanges(
        nodeId,
        componentType,
        parseActions(previous),
        parseActions(next),
      );
    },
    [nodeId, componentType, recordActionChanges],
  );

  const turnOffInCopy = useCallback(
    (note: ActionCopyNote) => {
      const agentId = note.copy.ownerNodeId;
      if (!agentId) return;
      updateNodeField(agentId, TOOL_CATALOG_FIELD, (value) =>
        parseCatalogRows(value).map((row) =>
          row.id === note.copy.id
            ? { ...row, actions: getActionsSwitchedOff(row.actions, note.tag) }
            : row,
        ),
      );
    },
    [updateNodeField],
  );

  return { notes, recordUntick, turnOffInCopy, dismissNote };
}
