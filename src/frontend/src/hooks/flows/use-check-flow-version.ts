import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type {
  FlowGraph,
  FlowType,
  FlowVersionRead,
  FlowVersionState,
} from "@/types/flow";
import { diffGraphs, isComponentRename } from "@/utils/flow-diff";
import { sameValue } from "@/utils/stable-stringify";
import {
  adoptServerVersion,
  attachTheirFlow,
  fetchServerFlow,
  readFlowVersionState,
  registerConflictState,
} from "./conflict-actions";
import { editableDraftGraph } from "./editable-draft-graph";
import { graphOf } from "./save-payload";
import { waitForSaveRequest } from "./save-queue";

export type VersionCheck =
  | { outcome: "current"; state?: FlowVersionRead }
  | { outcome: "adopted"; author: string | null }
  | { outcome: "conflict" };

const graphWithoutBuildVersion = (graph: FlowGraph | null) => {
  const nodes = (graph?.nodes ?? []).map((node) => {
    if (node.type !== "genericNode" || !node.data?.node) return node;
    const component = { ...node.data.node };
    delete component.lf_version;
    return { ...node, data: { ...node.data, node: component } };
  });
  return graphOf({ nodes, edges: graph?.edges ?? [] });
};

/**
 * Answers "is the flow on my screen still the flow on the server?".
 *
 * A save is not the only moment staleness matters — running is worse, because it
 * executes a version the flow no longer has and reports the result as if it were
 * current. Someone who has made no edits of their own has nothing to resolve, so
 * they get the newer version rather than a dialog.
 */
export const checkFlowVersion = async (
  flowId: string,
  currentUserId: string | null,
  deadline?: number,
): Promise<VersionCheck> => {
  const baseline = useFlowsManagerStore.getState().currentFlow;
  if (!baseline || baseline.id !== flowId || !baseline.version_token) {
    return { outcome: "current" };
  }

  const state = await waitForSaveRequest(
    readFlowVersionState(flowId),
    deadline,
  );
  if (!state?.version_token) return { outcome: "current" };
  if (state.version_token === baseline.version_token) {
    return { outcome: "current", state };
  }
  return settleNewerVersion(
    flowId,
    baseline,
    state,
    state.version_token,
    currentUserId,
    deadline,
  );
};

/**
 * Takes a newer version of the open flow, or raises a conflict about it when the person edited. The
 * conflict names author, and keeping mine builds on currentToken, the server's version now. baseline
 * is the saved copy the caller compared, the version the canvas was built on.
 */
export const settleNewerVersion = async (
  flowId: string,
  baseline: FlowType,
  author: Omit<FlowVersionState, "version_token">,
  currentToken: string,
  currentUserId: string | null,
  deadline?: number,
): Promise<VersionCheck> => {
  const theirFlow = await waitForSaveRequest(fetchServerFlow(flowId), deadline);
  const manager = useFlowsManagerStore.getState();
  if (manager.currentFlow?.id !== flowId) {
    return { outcome: "current" };
  }
  const live = useFlowStore.getState();
  const settingsBase = manager.flowBeforeHeaderRefresh ?? baseline;

  // Whether the person edited, not whether the graph differs: hydration rewrites
  // nodes on every open, so a diff here turned a plain run into a conflict.
  if (!live.userEditedSinceLoad) {
    if (!theirFlow && deadline !== undefined)
      throw new Error("Cannot refresh the open flow");
    if (theirFlow) adoptServerVersion(theirFlow, settingsBase);
    return { outcome: "adopted", author: author.last_modified_by_username };
  }

  const draftMatchesSavedGraph = sameValue(
    graphWithoutBuildVersion(baseline.data),
    graphWithoutBuildVersion(editableDraftGraph()),
  );
  if (
    draftMatchesSavedGraph &&
    theirFlow?.data &&
    baseline.data &&
    diffGraphs(baseline.data, theirFlow.data).every(isComponentRename)
  ) {
    adoptServerVersion(theirFlow, settingsBase);
    return { outcome: "current" };
  }

  registerConflictState({
    flowId,
    authorId: author.last_modified_by,
    authorName: author.last_modified_by_username,
    modifiedAt: author.updated_at,
    expectedToken: baseline.version_token ?? null,
    currentToken,
    currentUserId,
    theirFlow,
  });
  return { outcome: "conflict" };
};

/**
 * Raise a conflict when work was built on a version the server has moved past.
 *
 * Used after restoring a draft: the restored graph is unsaved work whose token is
 * older than the flow's, and nothing else would notice — the baseline reloaded
 * with the page is already current, so comparing against it finds nothing.
 */
export const raiseConflictForStaleWork = async (
  flowId: string,
  builtOnToken: string | null,
  currentUserId: string | null,
): Promise<boolean> => {
  if (!builtOnToken) return false;

  const state = await readFlowVersionState(flowId);
  if (!state?.version_token || state.version_token === builtOnToken) {
    return false;
  }

  registerConflictState({
    flowId,
    authorId: state.last_modified_by,
    authorName: state.last_modified_by_username,
    modifiedAt: state.updated_at,
    expectedToken: builtOnToken,
    currentToken: state.version_token,
    currentUserId,
  });
  await attachTheirFlow(flowId);
  return true;
};
