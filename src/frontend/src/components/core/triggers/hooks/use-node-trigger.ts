import {
  type TriggerRead,
  useTriggersQuery,
} from "@/controllers/API/queries/triggers";
import useFlowsManagerStore from "@/stores/flowsManagerStore";

/** Removed nodes keep their history and can push a restored node past the first page. */
export function useFlowTriggers(enabled = true) {
  const flowId = useFlowsManagerStore((state) => state.currentFlowId);
  return useTriggersQuery(
    { flowId },
    { enabled: enabled && Boolean(flowId), allPages: true },
  );
}

/**
 * The trigger row a canvas node was reconciled into, found by flow and node
 * id. Every trigger node on the canvas reads the same per-flow query, so one
 * poll serves them all. `undefined` until the flow has been saved.
 */
export function useNodeTrigger(
  nodeId: string,
  enabled = true,
): { trigger: TriggerRead | undefined; isLoading: boolean } {
  const query = useFlowTriggers(enabled);
  return {
    trigger: query.data?.find((row) => row.node_id === nodeId),
    isLoading: query.isLoading,
  };
}
