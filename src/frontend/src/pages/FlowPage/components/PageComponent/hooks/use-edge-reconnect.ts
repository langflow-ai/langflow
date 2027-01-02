import { type Connection, type Edge, reconnectEdge } from "@xyflow/react";
import { useCallback, useRef } from "react";
import { fieldMappingAfterReconnect } from "@/components/core/fieldMapping/resolve-field-mapping";
import { useFieldMappingStore } from "@/stores/fieldMappingStore";
import useFlowStore from "@/stores/flowStore";
import type { EdgeType } from "@/types/flow";
import {
  isValidConnection,
  newEdgeId,
  scapeJSONParse,
} from "@/utils/reactflowUtils";

/**
 * Handlers for dragging an end of an edge to another handle.
 *
 * An edge dropped where it can't connect is removed when the drag ends, as
 * before. An edge whose new input can take only one field of its output keeps
 * its old ends until the field picker saves, so canceling the picker leaves
 * the edge as it was.
 */
export function useEdgeReconnect() {
  const setEdges = useFlowStore((state) => state.setEdges);
  const openFieldMapping = useFieldMappingStore(
    (state) => state.openFieldMapping,
  );
  // False from the start of a drag until a handle takes the edge.
  const reconnected = useRef(true);

  const onReconnectStart = useCallback(() => {
    reconnected.current = false;
  }, []);

  const onReconnect = useCallback(
    (oldEdge: EdgeType, newConnection: Connection) => {
      // Read the canvas as it is now. These handlers live across renders, so
      // nodes and edges captured at render time would miss components added
      // since. The moved edge gives up its old handles, so it can't block the
      // new ones.
      const { nodes, edges } = useFlowStore.getState();
      const otherEdges = edges.filter((edge) => edge.id !== oldEdge.id);
      if (!isValidConnection(newConnection, nodes, otherEdges)) return;

      reconnected.current = true;
      const mapping = fieldMappingAfterReconnect(oldEdge, newConnection, nodes);
      if (mapping.needsPicker) {
        // The new input can take only one field. The picker replaces the old
        // edge when it saves.
        openFieldMapping({
          mode: "create",
          connection: newConnection,
          replaceEdgeId: oldEdge.id,
        });
        return;
      }
      oldEdge.data = {
        targetHandle: scapeJSONParse(newConnection.targetHandle!),
        sourceHandle: scapeJSONParse(newConnection.sourceHandle!),
        ...(mapping.fieldMapping && { fieldMapping: mapping.fieldMapping }),
      };
      setEdges((els) =>
        reconnectEdge(oldEdge, newConnection, els, {
          shouldReplaceId: true,
          getEdgeId: newEdgeId,
        }),
      );
    },
    [setEdges, openFieldMapping],
  );

  const onReconnectEnd = useCallback(
    (_: unknown, edge: Edge): void => {
      if (!reconnected.current) {
        setEdges((eds) => eds.filter((edg) => edg.id !== edge.id));
      }
      reconnected.current = true;
    },
    [setEdges],
  );

  return { onReconnectStart, onReconnect, onReconnectEnd };
}
