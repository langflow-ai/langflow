import { useCallback } from "react";
import { useLocation, useParams } from "react-router-dom";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import {
  flowRunPath,
  RUN_SEARCH_PARAM,
  searchWithPinnedRun,
} from "@/pages/FlowPage/run-link";
import { showRunDataPanel } from "@/pages/FlowPage/show-run-data";

/**
 * Opens a run in the canvas run inspector: the flow page with the run pinned
 * through `?run=`, which shows the inspection panel on the **Run data** tab.
 *
 * On that flow already, only the query changes. The canvas, its unsaved edits,
 * and any build that is running stay as they are.
 */
export function useInspectRunOnCanvas(): (
  flowId: string,
  runId: string,
) => void {
  const navigate = useCustomNavigate();
  const { id: currentFlowId } = useParams();
  const { search } = useLocation();

  return useCallback(
    (flowId: string, runId: string) => {
      if (flowId !== currentFlowId) {
        navigate(flowRunPath(flowId, runId));
      } else if (new URLSearchParams(search).get(RUN_SEARCH_PARAM) === runId) {
        // The run is pinned already, so the link would not change the URL and
        // the `?run=` sync would not show the panel. Show it here. Navigating
        // to the same address would also trip the flow page's leave guard.
        showRunDataPanel();
      } else {
        navigate({ search: searchWithPinnedRun(search, runId) });
      }
    },
    [currentFlowId, navigate, search],
  );
}
