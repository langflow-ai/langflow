import { useCallback } from "react";
import { useLocation, useParams } from "react-router-dom";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import { flowRunPath, searchWithPinnedRun } from "@/pages/FlowPage/run-link";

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
      if (flowId === currentFlowId) {
        navigate({ search: searchWithPinnedRun(search, runId) });
      } else {
        navigate(flowRunPath(flowId, runId));
      }
    },
    [currentFlowId, navigate, search],
  );
}
