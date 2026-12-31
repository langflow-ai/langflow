import { queryClient } from "@/contexts";
import { api } from "@/controllers/API/api";
import { getURL } from "@/controllers/API/helpers/constants";
import {
  holdsUnsavedEdit,
  mayRepaintAgentChange,
} from "@/hooks/flows/agent-repaint-guard";
import { agentTouchedNodeIds } from "@/hooks/flows/agent-touched-nodes";
import { queueTail } from "@/hooks/flows/use-autosave-flow";
import { useAgentActivityStore } from "@/stores/agentActivityStore";
import useFlowConflictStore from "@/stores/flowConflictStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type { FlowType } from "@/types/flow";

const OPEN_LIMIT_MS = 10_000;
const POLL_MS = 50;

export type ApplyFlow = (
  flow: FlowType,
  options: { fitView: boolean; refreshModels: boolean },
) => void;

/** The flow on the canvas, or null on every other page. */
export function openFlowId(): string | null {
  const { onFlowPage, currentFlow } = useFlowStore.getState();
  return onFlowPage ? (currentFlow?.id ?? null) : null;
}

/** The flow the address names, which the canvas may still be loading. */
export const routeFlowId = (): string | null =>
  /\/flow\/([^/]+)/.exec(window.location.pathname)?.[1] ?? null;

/** Puts the person's own edits on the server first, so a server-side edit builds on them. */
export async function saveOpenEdits(
  saveFlow: () => Promise<void>,
): Promise<boolean> {
  const flowId = openFlowId();
  if (!flowId) return true;
  await queueTail(flowId);
  if (holdsUnsavedEdit(flowId)) {
    try {
      await saveFlow();
    } catch {
      return false;
    }
  }
  return useFlowConflictStore.getState().conflict?.flowId !== flowId;
}

/**
 * Repaints the canvas with what the server saved, as one step the person can undo.
 * False when the person edited meanwhile: their work stays, and the conflict dialog offers the rest.
 */
export async function paintOpenFlow(
  flowId: string,
  applyFlow: ApplyFlow,
): Promise<boolean> {
  if (openFlowId() !== flowId) return true;
  if (!(await mayRepaintAgentChange(flowId))) return false;
  const { data } = await api.get<FlowType>(`${getURL("FLOWS")}/${flowId}`);
  if (openFlowId() !== flowId) return true;
  if (holdsUnsavedEdit(flowId)) return mayRepaintAgentChange(flowId);
  const { nodes, edges } = useFlowStore.getState();
  useFlowsManagerStore.getState().takeSnapshot();
  applyFlow(data, {
    fitView: (data.data?.nodes.length ?? 0) !== nodes.length,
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
  return true;
}

export function refreshFlowLists(): void {
  void queryClient.invalidateQueries({ queryKey: ["useGetFolder"] });
  void queryClient.invalidateQueries({ queryKey: ["useGetFolders"] });
}

export async function waitUntil(
  ready: () => boolean,
  signal: AbortSignal,
  limitMs = OPEN_LIMIT_MS,
): Promise<boolean> {
  const deadline = performance.now() + limitMs;
  while (!ready()) {
    signal.throwIfAborted();
    if (performance.now() > deadline) return false;
    await new Promise((resolve) => setTimeout(resolve, POLL_MS));
  }
  return true;
}
