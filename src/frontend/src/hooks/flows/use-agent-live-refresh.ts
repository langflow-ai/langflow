import { useEffect, useRef } from "react";
import { api } from "@/controllers/API/api";
import { getURL } from "@/controllers/API/helpers/constants";
import { mayRepaintAgentChange } from "@/hooks/flows/agent-repaint-guard";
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
 * locked for the whole run, and work the person had not saved when it began
 * is never painted over: see mayRepaintAgentChange.
 */
export function useAgentLiveRefresh(
  flowId: string | undefined,
  isAgentWorking: boolean,
  events: FlowEvent[],
): void {
  const applyFlowToCanvas = useApplyFlowToCanvas();
  const changes = events.filter((e) => e.type !== "flow_settled");
  const changeCount = changes.length;
  const addCount = changes.filter((e) => e.type === "component_added").length;
  const stillAdding = changes[changeCount - 1]?.type === "component_added";
  // Additions already framed in this run; the settle reload frames the rest.
  const framedAdds = useRef(0);

  useEffect(() => {
    if (addCount < framedAdds.current) framedAdds.current = 0;
    if (!flowId || !isAgentWorking || changeCount === 0) return;
    // Framed once the agent stops adding, so every component it placed is in
    // view before it starts connecting them.
    const frame = !stillAdding && addCount > framedAdds.current;

    // Aborted by the next change, so an older response never repaints over a
    // newer one, and by the end of the run, when the settle reload takes over.
    const controller = new AbortController();
    mayRepaintAgentChange(flowId)
      .then((mayRepaint) =>
        mayRepaint && !controller.signal.aborted
          ? api.get<FlowType>(`${getURL("FLOWS")}/${flowId}`, {
              signal: controller.signal,
            })
          : null,
      )
      .then((response) => {
        if (!response || controller.signal.aborted) return;
        if (useFlowsManagerStore.getState().currentFlowId !== flowId) return;
        const { nodes, edges } = useFlowStore.getState();
        applyFlowToCanvas(response.data, {
          fitView: frame,
          refreshModels: false,
        });
        if (frame) framedAdds.current = addCount;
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
  }, [
    flowId,
    isAgentWorking,
    changeCount,
    addCount,
    stillAdding,
    applyFlowToCanvas,
  ]);

  useEffect(
    () => () => useAgentActivityStore.getState().clearTouched(),
    [flowId],
  );
}
