import useFlowHistoryRepairStore, {
  type FlowHistoryProblem,
} from "@/stores/flowHistoryRepairStore";
import useVersionPreviewStore from "@/stores/versionPreviewStore";
import type { FlowOperation } from "@/utils/flow-operations/apply";
import { fixesForEdges } from "@/utils/flow-operations/edge-fixes";

/** One violation in a refused write's 422, as the server reports it. */
export type GraphViolation = {
  code: string;
  message: string;
  resolution: "auto" | "manual";
  edge_id?: string;
};

/**
 * The fixes the preview made for the edges `violations` name: what a refused
 * restore is resent with (see edge-fixes). Empty when the preview fixed none.
 */
export function previewFixesFor(violations: GraphViolation[]): FlowOperation[] {
  return fixesForEdges(
    useVersionPreviewStore.getState().previewFixes,
    new Set(violations.map((violation) => violation.edge_id ?? "")),
  );
}

/**
 * The violations a restore was refused for, split by who can fix them, or
 * null for any other failure.
 */
// biome-ignore lint/suspicious/noExplicitAny: axios error shape
export function refusedViolations(err: any): {
  manual: GraphViolation[];
  auto: GraphViolation[];
} | null {
  const detail = err?.response?.data?.detail;
  if (err?.response?.status !== 422 || detail?.code !== "FLOW_GRAPH_INVALID")
    return null;
  const violations: GraphViolation[] = detail.violations ?? [];
  if (violations.length === 0) return null;
  return {
    manual: violations.filter((violation) => violation.resolution === "manual"),
    auto: violations.filter((violation) => violation.resolution === "auto"),
  };
}

/**
 * Ask the user whether to restore with the fixes the server can make itself
 * (violations marked `auto`). Resolves with the answer of `resend` when the
 * user agrees, or null when the user cancels; rejects when `resend` fails.
 */
export function askToRestoreWithFixes<T>(
  violations: GraphViolation[],
  resend: () => Promise<T>,
): Promise<T | null> {
  const store = useFlowHistoryRepairStore;
  return new Promise<T | null>((resolve, reject) => {
    let settled = false;
    const problem: FlowHistoryProblem = {
      code: "FLOW_GRAPH_INVALID",
      graph: "submitted",
      action: "restore",
      violations: [...new Set(violations.map((violation) => violation.code))],
      repair: async () => {
        settled = true;
        unsubscribe();
        try {
          resolve(await resend());
        } catch (err) {
          // The hook reports the failure; the dialog closes.
          reject(err);
        }
      },
    };
    // Cancel, Escape and the close button clear the problem.
    const unsubscribe = store.subscribe((state) => {
      if (state.problem === problem || settled) return;
      settled = true;
      unsubscribe();
      resolve(null);
    });
    store.getState().setProblem(problem);
  });
}
