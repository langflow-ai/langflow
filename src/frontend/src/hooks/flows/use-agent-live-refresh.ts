import { useEffect } from "react";
import { api } from "@/controllers/API/api";
import { getURL } from "@/controllers/API/helpers/constants";
import { agentTouchedNodeIds } from "@/hooks/flows/agent-touched-nodes";
import useApplyFlowToCanvas from "@/hooks/flows/use-apply-flow-to-canvas";
import { useAgentActivityStore } from "@/stores/agentActivityStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type { FlowType } from "@/types/flow";
import type { FlowEvent } from "@/types/flow-events";

/**
 * Paints each edit an outside agent saves while it works, instead of waiting
 * for the work to settle, and marks the components it changed. The canvas is
 * locked for the whole run, so a reload cannot overwrite edits of the person
 * watching.
 */
export function useAgentLiveRefresh(
  flowId: string | undefined,
  isAgentWorking: boolean,
  events: FlowEvent[],
): void {
  const applyFlowToCanvas = useApplyFlowToCanvas();
  const changeCount = events.filter((e) => e.type !== "flow_settled").length;

  useEffect(() => {
    if (!flowId || !isAgentWorking || changeCount === 0) return;

    // Aborted by the next change, so an older response never repaints over a
    // newer one, and by the end of the run, when the settle reload takes over.
    const controller = new AbortController();
    api
      .get<FlowType>(`${getURL("FLOWS")}/${flowId}`, {
        signal: controller.signal,
      })
      .then((response) => {
        if (controller.signal.aborted) return;
        if (useFlowsManagerStore.getState().currentFlowId !== flowId) return;
        const { nodes, edges } = useFlowStore.getState();
        // A new component can land off screen, so its arrival frames the whole
        // canvas; connections and edits keep the view where it is.
        const known = new Set(nodes.map((node) => node.id));
        const added = (response.data.data?.nodes ?? []).some(
          (node) => !known.has(node.id),
        );
        applyFlowToCanvas(response.data, {
          fitView: added,
          refreshModels: false,
        });
        const painted = useFlowStore.getState();
        useAgentActivityStore
          .getState()
          .markTouched(
            agentTouchedNodeIds(
              { nodes, edges },
              { nodes: painted.nodes, edges: painted.edges },
            ),
          );
      })
      .catch((error) => {
        if (error?.name === "CanceledError") return;
        // The settle reload repeats this fetch and reports a failure there.
        console.warn("[useAgentLiveRefresh] Live refresh failed:", error);
      });

    return () => controller.abort();
  }, [flowId, isAgentWorking, changeCount, applyFlowToCanvas]);

  useEffect(
    () => () => useAgentActivityStore.getState().clearTouched(),
    [flowId],
  );
}
