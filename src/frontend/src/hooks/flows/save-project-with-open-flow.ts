import axios from "axios";
import { get, has, pick } from "lodash";
import { DEFAULT_TIMEOUT } from "@/constants/constants";
import type { FlowRewrite, ProjectSaveResult } from "@/pages/MainPage/entities";
import useAuthStore from "@/stores/authStore";
import useFlowConflictStore from "@/stores/flowConflictStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type {
  AllNodeType,
  FlowGraph,
  FlowType,
  FlowVersionRead,
} from "@/types/flow";
import { clearConflictDraft } from "@/utils/conflict-draft";
import { applyGraphChange } from "@/utils/flow-graph-change";
import { reachedByRefreshes } from "@/utils/load-refreshes";
import { sameValue } from "@/utils/stable-stringify";
import { attachTheirFlow } from "./conflict-actions";
import { flowSettingKeys, unchangedFlowSettings } from "./save-payload";
import { runInSaveQueue, waitForSaveRequest } from "./save-queue";
import { checkFlowVersion, settleNewerVersion } from "./use-check-flow-version";

const isTemplateValue = (path: string[]) =>
  path.length === 5 &&
  path[0] === "data" &&
  path[1] === "node" &&
  path[2] === "template" &&
  path[4] === "value";

const isUnsentCanvasEdit = (flowId: string, baseline: FlowGraph) => {
  const baseNodes = new Map(baseline.nodes.map((node) => [node.id, node]));
  return (node: AllNodeType, path: string[]) => {
    const base = baseNodes.get(node.id);
    const was = get(base, path);
    const now = get(node, path);
    const changed = has(base, path) !== has(node, path) || !sameValue(was, now);
    if (!changed) return false;
    const fromRefresh =
      isTemplateValue(path) &&
      reachedByRefreshes(flowId, node.id, path[3], now);
    return !fromRefresh;
  };
};

const replayOf = (rewrite: FlowRewrite) => (graph: FlowGraph) =>
  applyGraphChange(graph, rewrite.change).graph;

const mergeFlowSettings = (
  original: FlowType,
  applied: FlowType,
  state?: FlowVersionRead,
) => {
  const manager = useFlowsManagerStore.getState();
  const saved = manager.currentFlow;
  const live = useFlowStore.getState();
  const draft = live.currentFlow;
  if (
    !saved ||
    saved.data !== applied.data ||
    draft?.id !== applied.id ||
    draft.version_token !== applied.version_token ||
    saved.version_token !== applied.version_token
  )
    return;
  const refreshed = flowSettingKeys.filter(
    (key) => saved[key] !== applied[key],
  );
  const settings = {
    ...pick(state?.settings ?? applied, flowSettingKeys),
    ...pick(saved, refreshed),
    updated_at:
      saved.updated_at !== applied.updated_at
        ? saved.updated_at
        : (state?.updated_at ?? saved.updated_at),
  };
  const keys = [...flowSettingKeys, "updated_at"] as const;
  const unchanged: (keyof typeof settings)[] = unchangedFlowSettings(
    draft,
    original,
  );
  if (draft.updated_at === applied.updated_at) unchanged.push("updated_at");
  if (unchanged.some((key) => draft[key] !== settings[key])) {
    live.setCurrentFlow({ ...draft, ...pick(settings, unchanged) });
  }
  if (
    manager.flowBeforeHeaderRefresh ||
    keys.some((key) => saved[key] !== settings[key])
  ) {
    manager.setSavedFlow({ ...saved, ...settings });
  }
};

const mergeIntoDraft = (
  baseline: FlowType,
  draft: FlowType,
  rewrite: FlowRewrite,
) => {
  const flowId = draft.id;
  const live = useFlowStore.getState();
  const baseGraph = {
    nodes: baseline.data?.nodes ?? [],
    edges: baseline.data?.edges ?? [],
  };
  const keepsEdit = live.userEditedSinceLoad
    ? isUnsentCanvasEdit(flowId, baseGraph)
    : undefined;
  const { graph: mergedDraft, kept } = applyGraphChange(
    { nodes: draft.data?.nodes ?? [], edges: draft.data?.edges ?? [] },
    rewrite.change,
    keepsEdit,
  );
  const saved = {
    version_token: rewrite.version_token,
    updated_at: rewrite.updated_at,
  };
  const keptPaths = new Set(
    kept.map(({ nodeId, path }) => JSON.stringify([nodeId, ...path])),
  );
  const isKept = (node: AllNodeType, path: string[]) =>
    keptPaths.has(JSON.stringify([node.id, ...path]));
  const manager = useFlowsManagerStore.getState();
  manager.rewriteHistory(
    flowId,
    (step) =>
      applyGraphChange(
        step,
        rewrite.change,
        (node, path) => isKept(node, path) && !!keepsEdit?.(node, path),
      ).graph,
  );
  const { graph } = applyGraphChange(
    { nodes: live.nodes, edges: live.edges },
    rewrite.change,
    isKept,
  );
  live.setNodesAndEdges(graph.nodes, graph.edges, { autoSave: false });
  const beforeRefresh = manager.flowBeforeHeaderRefresh;
  const refreshedSettings = beforeRefresh
    ? pick(baseline, unchangedFlowSettings(draft, beforeRefresh))
    : {};
  live.setCurrentFlow({
    ...draft,
    ...refreshedSettings,
    ...saved,
    data: { ...draft.data, ...mergedDraft } as FlowType["data"],
  });
  const applied = {
    ...baseline,
    ...saved,
    data: {
      ...baseline.data,
      ...applyGraphChange(baseGraph, rewrite.change).graph,
    } as FlowType["data"],
  };
  manager.setSavedFlow(applied);
  return {
    applied,
    keptFields: kept.filter(({ path }) => isTemplateValue(path)).length,
  };
};

const settleRewrite = async (
  flowId: string,
  rewrite: FlowRewrite,
  deadline?: number,
): Promise<number> => {
  const manager = useFlowsManagerStore.getState();
  const baseline = manager.currentFlow;
  const draft = useFlowStore.getState().currentFlow;
  const replay = replayOf(rewrite);
  if (
    manager.currentFlowId !== flowId ||
    baseline?.id !== flowId ||
    draft?.id !== flowId ||
    baseline.version_token === rewrite.version_token
  ) {
    manager.rewriteHistory(flowId, replay);
    return 0;
  }

  const currentUserId = useAuthStore.getState().userData?.id ?? null;
  const { conflict, clearConflict } = useFlowConflictStore.getState();
  const baselineToken = baseline.version_token ?? null;
  const refusedByRewrite =
    conflict?.flowId === flowId &&
    conflict.currentToken === rewrite.version_token &&
    (conflict.expectedToken ?? null) === baselineToken;
  if (conflict?.flowId === flowId && !refusedByRewrite) {
    await attachTheirFlow(flowId, deadline);
    return 0;
  }
  if (refusedByRewrite) {
    clearConflict();
    clearConflictDraft(currentUserId, flowId);
  }

  if ((rewrite.built_on.version_token ?? null) !== baselineToken) {
    const { outcome } = await settleNewerVersion(
      flowId,
      baseline,
      rewrite.built_on,
      rewrite.version_token,
      currentUserId,
      deadline,
    );
    if (outcome === "current") manager.rewriteHistory(flowId, replay);
    return 0;
  }

  const { applied, keptFields } = mergeIntoDraft(baseline, draft, rewrite);
  const check = await checkFlowVersion(flowId, currentUserId, deadline);
  if (check.outcome === "current") {
    mergeFlowSettings(baseline, applied, check.state);
    const live = useFlowStore.getState();
    if (
      refusedByRewrite &&
      live.userEditedSinceLoad &&
      live.currentFlow?.id === flowId &&
      live.currentFlow.version_token === rewrite.version_token
    ) {
      live.autoSaveFlow?.();
    }
  }
  return keptFields;
};

const settleReply = async (
  openAtStart: string | undefined,
  saved: ProjectSaveResult,
  deadline?: number,
): Promise<ProjectSaveResult> => {
  let kept = 0;
  const rewrites = saved.flow_rewrites ?? {};
  for (const [flowId, rewrite] of Object.entries(rewrites)) {
    const manager = useFlowsManagerStore.getState();
    if (flowId === openAtStart)
      kept += await settleRewrite(flowId, rewrite, deadline);
    else if (flowId !== manager.currentFlowId) {
      manager.rewriteHistory(flowId, replayOf(rewrite));
    }
  }
  const open = useFlowsManagerStore.getState().currentFlow;
  if (open && (open.id !== openAtStart || !(open.id in rewrites))) {
    await checkFlowVersion(
      open.id,
      useAuthStore.getState().userData?.id ?? null,
      deadline,
    );
  }
  return kept
    ? { ...saved, fields_skipped: (saved.fields_skipped ?? 0) + kept }
    : saved;
};

/**
 * Saves a project and merges what the save says it wrote into the open flow.
 *
 * When the open flow belongs to the project, the save runs in that flow's save queue, so an
 * autosave fired meanwhile waits for the merge and goes out on the version the save wrote.
 */
export async function saveProjectWithOpenFlow(
  projectId: string,
  save: (deadline?: number) => Promise<ProjectSaveResult>,
): Promise<ProjectSaveResult> {
  const open = useFlowsManagerStore.getState().currentFlow;
  if (open?.folder_id !== projectId) {
    return settleReply(open?.id, await save());
  }
  const applying = runInSaveQueue(open.id, async () => {
    const deadline = Date.now() + (axios.defaults.timeout || DEFAULT_TIMEOUT);
    const reply = await waitForSaveRequest(save(deadline), deadline);
    if (!reply)
      throw new DOMException("Project save timed out", "TimeoutError");
    return settleReply(open.id, reply, deadline);
  });
  const [saved] = await Promise.all([
    applying,
    useFlowStore.getState().autoSaveFlow?.flush(),
  ]);
  return saved;
}
