import { useCallback } from "react";
import { api } from "@/controllers/API/api";
import { getURL } from "@/controllers/API/helpers/constants";
import useApplyFlowToCanvas from "@/hooks/flows/use-apply-flow-to-canvas";
import useSaveFlow from "@/hooks/flows/use-save-flow";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type { FlowType } from "@/types/flow";

export interface ScheduleRequest {
  flow_id: string;
  cron: string;
  interval_minutes: number | null;
  timezone: string;
}

/**
 * Schedule a flow the way the MCP `schedule_flow` tool does: the server adds
 * and turns on a Schedule Trigger with the person's own session. The canvas is
 * saved first so the server edits the latest flow, then reloads to show it.
 */
export function useAssistantSchedule() {
  const saveFlow = useSaveFlow();
  const applyFlowToCanvas = useApplyFlowToCanvas();

  return useCallback(
    async (request: ScheduleRequest) => {
      await saveFlow();
      await api.post(getURL("AGENTIC_ACTIONS_SCHEDULE"), request);
      const { data } = await api.get<FlowType>(
        `${getURL("FLOWS")}/${request.flow_id}`,
      );
      if (useFlowsManagerStore.getState().currentFlowId === request.flow_id) {
        applyFlowToCanvas(data, { fitView: false });
      }
    },
    [saveFlow, applyFlowToCanvas],
  );
}
