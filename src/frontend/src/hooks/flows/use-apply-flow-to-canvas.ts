import { cloneDeep } from "lodash";
import { useCallback } from "react";
import { useRefreshModelInputs } from "@/hooks/use-refresh-model-inputs";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type { FlowType } from "@/types/flow";
import { processFlows } from "@/utils/reactflowUtils";

/**
 * Returns a function that applies a flow to the canvas. This is the shared
 * pipeline used by both initial flow loading and version restore:
 *   processFlows → setCurrentFlow (→ resetFlow) → refreshAllModelInputs
 *
 * The input flow is deep-cloned before processing so callers retain their
 * original reference unmodified.
 */
const useApplyFlowToCanvas = () => {
  const setCurrentFlow = useFlowsManagerStore((state) => state.setCurrentFlow);
  const { refreshAllModelInputs } = useRefreshModelInputs();

  const applyFlowToCanvas = useCallback(
    (
      flow: FlowType,
      {
        fitView = true,
        refreshModels = true,
      }: { fitView?: boolean; refreshModels?: boolean } = {},
    ) => {
      // Clone so processFlows' in-place mutations don't corrupt the caller's data.
      const clonedFlow = cloneDeep(flow);
      const hadNodes = (clonedFlow.data?.nodes?.length ?? 0) > 0;
      processFlows([clonedFlow]);
      if (hadNodes && !clonedFlow.data?.nodes?.length) {
        throw new Error(
          "useApplyFlowToCanvas: processFlows destroyed all nodes — aborting to prevent canvas wipe",
        );
      }
      setCurrentFlow(clonedFlow);
      // Ask for a fit instead of running one now: the nodes have not been
      // measured yet, and a fit over unmeasured nodes silently drops them from
      // the bounding box. `useFitViewWhenMeasured` runs it once they all have
      // dimensions.
      //
      // An empty flow has nothing to frame, and a request left pending on one
      // would be answered by the first component the user drops — moving the
      // canvas out from under them mid-edit. Callers that merely refresh the
      // graph in place opt out entirely: re-framing a canvas the user is
      // working in is not theirs to do.
      if (fitView && clonedFlow.data?.nodes?.length) {
        useFlowStore.getState().requestFitView();
      }
      // A repaint while an outside agent works skips it: the reload when the
      // work settles refreshes the models once.
      if (refreshModels) {
        refreshAllModelInputs({ silent: true, origin: "load" }).catch((err) => {
          console.error(
            "useApplyFlowToCanvas: failed to refresh model inputs",
            err,
          );
        });
      }
    },
    [setCurrentFlow, refreshAllModelInputs],
  );

  return applyFlowToCanvas;
};

export default useApplyFlowToCanvas;
