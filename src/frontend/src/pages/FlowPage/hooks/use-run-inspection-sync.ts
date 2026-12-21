import { useEffect, useRef } from "react";
import { useParams, useSearchParams } from "react-router-dom";
import { ENABLE_INSPECTION_PANEL } from "@/customization/feature-flags";
import useFlowStore from "@/stores/flowStore";
import {
  isRunId,
  pinnedRunId,
  useRunInspectionStore,
} from "@/stores/runInspectionStore";

/** The query parameter that pins a run in the canvas inspector. */
export const RUN_SEARCH_PARAM = "run";

/**
 * Keeps the canvas run inspector in step with the flow page.
 *
 * - Switching flows clears the run selection.
 * - A pinned run lives in `?run=<runId>`, so a reload or a link shows the same
 *   run. Opening such a link selects the **Run data** tab and shows the
 *   inspection panel for this session, without changing the stored panel
 *   preference.
 * - The live run counts as finished once the canvas stops building.
 */
export function useRunInspectionSync(currentFlowId: string | undefined) {
  const { id } = useParams();
  const [params, setParams] = useSearchParams();
  // The route and the loaded flow disagree while a new flow loads. Wait for both.
  const flowId = currentFlowId && id === currentFlowId ? currentFlowId : null;
  const runParam = flowId ? params.get(RUN_SEARCH_PARAM) : null;
  const pinned = useRunInspectionStore((state) => pinnedRunId(state.selection));
  const liveRunRunning = useRunInspectionStore(
    (state) => state.liveRun !== null && state.liveRun.settledAt === null,
  );
  const isBuilding = useFlowStore((state) => state.isBuilding);
  // The run ID the URL and the store last agreed on; undefined before the
  // first sync for this flow. It keeps each side from undoing the other.
  const synced = useRef<string | null | undefined>(undefined);

  useEffect(() => {
    if (!flowId) return;
    useRunInspectionStore.getState().setFlow(flowId);
    synced.current = undefined;
  }, [flowId]);

  // URL to store. Runs first, so a link wins over the reset above.
  useEffect(() => {
    if (!flowId || synced.current === runParam) return;
    synced.current = runParam;
    const store = useRunInspectionStore.getState();
    if (isRunId(runParam)) {
      if (pinnedRunId(store.selection) === runParam) return;
      store.pinRun(runParam);
      store.setPanelTab("runData");
      if (ENABLE_INSPECTION_PANEL) {
        // In memory only: the stored preference stays as the builder set it.
        useFlowStore.setState({ inspectionPanelVisible: true });
      }
    } else if (runParam === null && store.selection.mode === "pinned") {
      store.followLatest();
    }
  }, [flowId, runParam]);

  // Store to URL. Reads the store directly: in the commit where a link pins a
  // run, the `pinned` value this render saw is already out of date. A `?run=`
  // value that is not a run ID is dropped here.
  useEffect(() => {
    if (!flowId) return;
    const desired = pinnedRunId(useRunInspectionStore.getState().selection);
    if (synced.current === desired) return;
    synced.current = desired;
    setParams(
      (previous) => {
        const next = new URLSearchParams(previous);
        if (desired) next.set(RUN_SEARCH_PARAM, desired);
        else next.delete(RUN_SEARCH_PARAM);
        return next;
      },
      { replace: true },
    );
  }, [flowId, pinned, runParam, setParams]);

  useEffect(() => {
    if (liveRunRunning && !isBuilding) {
      useRunInspectionStore.getState().settleLiveRun();
    }
  }, [liveRunRunning, isBuilding]);
}
