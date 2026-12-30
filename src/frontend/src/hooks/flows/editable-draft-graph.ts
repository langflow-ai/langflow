import { isEqual, omit, pick } from "lodash";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import useVersionPreviewStore from "@/stores/versionPreviewStore";
import type { FlowGraph, FlowType } from "@/types/flow";
import { UI_ONLY_NODE_KEYS } from "./save-payload";

/** The flow's own graph. The canvas shows another one while an old version is open. */
export const editableDraftGraph = (): FlowGraph =>
  useVersionPreviewStore.getState().draft ?? useFlowStore.getState();

/** Ignore changes made by the canvas and runs, and keys that disappear in JSON. */
const contentOf = (flow?: FlowType) => {
  const graph = flow?.data;
  return JSON.parse(
    JSON.stringify([
      flow?.id,
      flow?.name,
      flow?.description,
      flow?.folder_id,
      flow?.endpoint_name,
      flow?.locked,
      (graph?.nodes ?? []).map((node) =>
        omit(node, [...UI_ONLY_NODE_KEYS, "measured", "data.node.lf_version"]),
      ),
      (graph?.edges ?? []).map((edge) =>
        pick(edge, ["source", "sourceHandle", "target", "targetHandle"]),
      ),
    ]),
  );
};

export const hasFlowEdits = (flow?: FlowType, saved?: FlowType): boolean =>
  !isEqual(contentOf(flow), contentOf(saved));

/** Whether an old version is open and changes behind it aren't saved. Loading a flow would drop them. */
export const hasUnsavedDraft = (): boolean => {
  const { currentFlow, userEditedSinceLoad } = useFlowStore.getState();
  const saved = useFlowsManagerStore.getState().currentFlow;
  return (
    useVersionPreviewStore.getState().draft !== null &&
    userEditedSinceLoad &&
    hasFlowEdits(currentFlow, saved)
  );
};

/** Shows the flow again if the canvas shows an old version. */
export const showDraft = (): void => {
  const { draft } = useVersionPreviewStore.getState();
  if (!draft) return;
  useVersionPreviewStore.setState({ draft: null, previewId: null });
  useFlowStore.setState(draft);
};
