import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import useVersionPreviewStore from "@/stores/versionPreviewStore";
import { diffGraphs } from "@/utils/flow-diff";
import {
  attachTheirFlow,
  fetchAndAdoptServerVersion,
  fetchServerFlow,
  readFlowVersionState,
  registerConflictState,
} from "./conflict-actions";

export type VersionCheck =
  | { outcome: "current" }
  | { outcome: "adopted"; author: string | null }
  | { outcome: "conflict" };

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
): Promise<VersionCheck> => {
  const baseline = useFlowsManagerStore.getState().currentFlow;
  if (!baseline || baseline.id !== flowId || !baseline.version_token) {
    return { outcome: "current" };
  }

  const state = await readFlowVersionState(flowId);
  if (useVersionPreviewStore.getState().draft) return { outcome: "current" };
  if (!state?.version_token || state.version_token === baseline.version_token) {
    return { outcome: "current" };
  }

  // Whether the person edited, not whether the graph differs: hydration rewrites
  // nodes on every open, so a diff here turned a plain run into a conflict.
  if (!useFlowStore.getState().userEditedSinceLoad) {
    await fetchAndAdoptServerVersion(flowId);
    return { outcome: "adopted", author: state.last_modified_by_username };
  }

  // A token can move without the graph moving with it — a save whose response
  // never updated this client's baseline leaves the two out of step while the
  // content on both sides is identical. Raising a conflict then produces a
  // dialog offering a choice between nothing and nothing: "you have no unsaved
  // changes", "no changes to choose from". There is nothing to resolve, so the
  // newer token is simply taken.
  const theirFlow = await fetchServerFlow(flowId);
  const live = useFlowStore.getState();
  const base = baseline.data ?? null;
  const mine = { nodes: live.nodes, edges: live.edges };
  const nothingDiffers =
    theirFlow !== null &&
    base !== null &&
    diffGraphs(base, theirFlow.data ?? null).length === 0 &&
    diffGraphs(base, mine).length === 0;
  if (nothingDiffers) {
    // "current", not "adopted": adopting aborts the run so the person can look at
    // what arrived, and here nothing arrived — the graph is identical and only the
    // token moved. Stopping would swallow a run and ask them to press it again for
    // no reason they could see.
    await fetchAndAdoptServerVersion(flowId);
    return { outcome: "current" };
  }

  registerConflictState({
    flowId,
    authorId: state.last_modified_by,
    authorName: state.last_modified_by_username,
    modifiedAt: state.updated_at,
    expectedToken: baseline.version_token,
    currentToken: state.version_token,
    currentUserId,
  });
  await attachTheirFlow(flowId);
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
