import { create } from "zustand";

/**
 * Which run the canvas inspector shows.
 *
 * - `latest` follows the newest run: the run the canvas started most recently,
 *   or the newest recorded run before the canvas starts one.
 * - `pinned` stays on one run, picked from the run list or opened from a
 *   `?run=` link, until the builder clears it.
 */
export type RunSelection =
  | { mode: "latest" }
  | { mode: "pinned"; runId: string };

export type InspectionPanelTab = "parameters" | "runData";

/** The run the canvas started most recently. */
export interface LiveRun {
  runId: string;
  /** When the canvas build ended, in epoch milliseconds; null while it runs. */
  settledAt: number | null;
}

interface RunInspectionState {
  flowId: string | null;
  selection: RunSelection;
  liveRun: LiveRun | null;
  /** Build number shown per component, counting from 1. Reset when the run changes. */
  executionByComponent: Record<string, number>;
  /** Tab the inspection panel shows. Kept when the selected component changes. */
  panelTab: InspectionPanelTab;
  /** Starts tracking a flow. Switching to another flow clears the run selection. */
  setFlow: (flowId: string | null) => void;
  /** Records that the canvas started `runId` for `flowId`. Ignored for another flow. */
  noteLiveRun: (flowId: string, runId: string) => void;
  /** Records that the live run's build ended. */
  settleLiveRun: (at?: number) => void;
  pinRun: (runId: string) => void;
  followLatest: () => void;
  setExecution: (componentId: string, execution: number) => void;
  setPanelTab: (tab: InspectionPanelTab) => void;
}

const LATEST: RunSelection = { mode: "latest" };

const RUN_ID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Run IDs are UUIDs; anything else in a `?run=` link is ignored. */
export function isRunId(value: string | null | undefined): value is string {
  return typeof value === "string" && RUN_ID_PATTERN.test(value);
}

/** The pinned run, or null when the inspector follows the latest run. */
export function pinnedRunId(selection: RunSelection): string | null {
  return selection.mode === "pinned" ? selection.runId : null;
}

/**
 * The run the inspector shows. In `latest` mode it is the run the canvas
 * started, or `newestRecordedRunId` before the canvas has started one.
 */
export function resolveSelectedRunId(
  state: Pick<RunInspectionState, "selection" | "liveRun">,
  newestRecordedRunId: string | null | undefined,
): string | null {
  if (state.selection.mode === "pinned") return state.selection.runId;
  return state.liveRun?.runId ?? newestRecordedRunId ?? null;
}

export const useRunInspectionStore = create<RunInspectionState>((set, get) => ({
  flowId: null,
  selection: LATEST,
  liveRun: null,
  executionByComponent: {},
  panelTab: "parameters",
  setFlow: (flowId) => {
    if (get().flowId === flowId) return;
    set({
      flowId,
      selection: LATEST,
      liveRun: null,
      executionByComponent: {},
    });
  },
  noteLiveRun: (flowId, runId) => {
    const state = get();
    if (!runId || state.flowId === null || state.flowId !== flowId) return;
    if (state.liveRun?.runId === runId) {
      // A resumed run keeps its ID. It is running again until it ends.
      set({ liveRun: { runId, settledAt: null } });
      return;
    }
    set({
      liveRun: { runId, settledAt: null },
      ...(state.selection.mode === "latest"
        ? { executionByComponent: {} }
        : {}),
    });
  },
  settleLiveRun: (at = Date.now()) => {
    const { liveRun } = get();
    if (!liveRun || liveRun.settledAt !== null) return;
    set({ liveRun: { ...liveRun, settledAt: at } });
  },
  pinRun: (runId) => {
    if (pinnedRunId(get().selection) === runId) return;
    set({ selection: { mode: "pinned", runId }, executionByComponent: {} });
  },
  followLatest: () => {
    if (get().selection.mode === "latest") return;
    set({ selection: LATEST, executionByComponent: {} });
  },
  setExecution: (componentId, execution) => {
    if (get().executionByComponent[componentId] === execution) return;
    set((state) => ({
      executionByComponent: {
        ...state.executionByComponent,
        [componentId]: execution,
      },
    }));
  },
  setPanelTab: (panelTab) => set({ panelTab }),
}));
