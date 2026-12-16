import { useEffect } from "react";
import { api } from "@/controllers/API/api";
import { getURL } from "@/controllers/API/helpers/constants";
import useApplyFlowToCanvas from "@/hooks/flows/use-apply-flow-to-canvas";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type { FlowType } from "@/types/flow";
import type { FlowEvent } from "@/types/flow-events";

/**
 * Paints each edit an outside agent saves while it works, instead of waiting
 * for the work to settle. The canvas is locked for the whole run, so a reload
 * cannot overwrite edits of the person watching.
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
        applyFlowToCanvas(response.data, {
          fitView: false,
          refreshModels: false,
        });
      })
      .catch((error) => {
        if (error?.name === "CanceledError") return;
        // The settle reload repeats this fetch and reports a failure there.
        console.warn("[useAgentLiveRefresh] Live refresh failed:", error);
      });

    return () => controller.abort();
  }, [flowId, isAgentWorking, changeCount, applyFlowToCanvas]);
}
