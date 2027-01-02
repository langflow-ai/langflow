import { queueTail } from "@/hooks/flows/use-autosave-flow";
import { checkFlowVersion } from "@/hooks/flows/use-check-flow-version";
import useAuthStore from "@/stores/authStore";
import useFlowConflictStore from "@/stores/flowConflictStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { diffGraphs } from "@/utils/flow-diff";

/** Whether the canvas holds an edit of the person's that no save has carried yet. */
export function holdsUnsavedEdit(flowId: string): boolean {
  const live = useFlowStore.getState();
  // The flag rules out hydration, which rewrites nodes on every open; the diff rules out saved edits.
  if (!live.userEditedSinceLoad) return false;
  const saved = useFlowsManagerStore.getState().currentFlow;
  if (saved?.id !== flowId || !saved.data) return true;
  return (
    diffGraphs(saved.data, { nodes: live.nodes, edges: live.edges }).length > 0
  );
}

/**
 * Whether an outside agent's saved change may replace the canvas.
 *
 * A repaint replaces the canvas and the baseline together, so it would drop an
 * edit the person has not saved, or one a refused save left in a conflict, and
 * Review changes would then find nothing of theirs. That work stays on the
 * canvas, and the conflict dialog offers the agent's change instead.
 */
export async function mayRepaintAgentChange(flowId: string): Promise<boolean> {
  // A save in flight decides it: it either lands or comes back refused.
  await queueTail(flowId);
  if (useFlowConflictStore.getState().conflict?.flowId === flowId) {
    return false;
  }
  if (!holdsUnsavedEdit(flowId)) return true;
  const userId = useAuthStore.getState().userData?.id ?? null;
  await checkFlowVersion(flowId, userId);
  return false;
}
