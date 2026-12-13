import useFlowStore from "@/stores/flowStore";
import useVersionPreviewStore from "@/stores/versionPreviewStore";
import type { FlowGraph } from "@/types/flow";

export const editableDraftGraph = (): FlowGraph => {
  const { nodes, edges, currentFlow } = useFlowStore.getState();
  if (
    useVersionPreviewStore.getState().previewLabel === null ||
    !currentFlow?.data
  )
    return { nodes, edges };
  return { nodes: currentFlow.data.nodes, edges: currentFlow.data.edges };
};
