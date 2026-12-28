import { useCallback } from "react";
import { NODE_WIDTH } from "@/constants/constants";
import { api } from "@/controllers/API/api";
import { getURL } from "@/controllers/API/helpers/constants";
import useApplyFlowToCanvas from "@/hooks/flows/use-apply-flow-to-canvas";
import useSaveFlow from "@/hooks/flows/use-save-flow";
import useAssistantManagerStore from "@/stores/assistantManagerStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type { FlowType } from "@/types/flow";

export interface ScheduleRequest {
  flow_id: string;
  cron: string;
  interval_minutes: number | null;
  timezone: string;
}

/** What happened, named so the card can say it in the person's language. */
export type ScheduleOutcome =
  | "done"
  | "reloadFailed"
  | "changed"
  | "alreadyScheduled"
  | "notFound"
  | "invalidSchedule"
  | "failed"
  | "notSaved";

const REFUSALS: Record<string, ScheduleOutcome> = {
  already_scheduled: "alreadyScheduled",
  not_found: "notFound",
  invalid_schedule: "invalidSchedule",
};

// About half the height of a Schedule component, so its middle lands in the middle of the view.
const SCHEDULE_NODE_HALF_HEIGHT = 190;

/** Pan to the new component at the current zoom; a fit would run before the new node is measured. */
function showNode(flow: FlowType, nodeId: unknown) {
  const node = flow.data?.nodes?.find((candidate) => candidate.id === nodeId);
  const canvas = useFlowStore.getState().reactFlowInstance;
  if (!node || !canvas) return;
  canvas.setCenter(
    node.position.x + NODE_WIDTH / 2,
    node.position.y + SCHEDULE_NODE_HALF_HEIGHT,
    { zoom: canvas.getZoom(), duration: 300 },
  );
}

function scheduleNodeId(flow: FlowType): unknown {
  return flow.data?.nodes?.find((node) => node.data?.type === "ScheduleTrigger")
    ?.id;
}

function refusalOutcome(error: unknown): ScheduleOutcome {
  const detail = (error as { response?: { data?: { detail?: unknown } } })
    ?.response?.data?.detail;
  const code = (detail as { code?: unknown } | undefined)?.code;
  return (typeof code === "string" && REFUSALS[code]) || "failed";
}

/**
 * Schedule a flow the way the MCP `schedule_flow` tool does: the server adds
 * and turns on a Schedule Trigger with the person's own session. The canvas
 * is saved first and stays locked until it shows the server's flow, so no
 * edit made meanwhile is lost.
 */
export function useAssistantSchedule() {
  const saveFlow = useSaveFlow();
  const applyFlowToCanvas = useApplyFlowToCanvas();

  return useCallback(
    async (request: ScheduleRequest): Promise<ScheduleOutcome> => {
      // Load the server's flow into the canvas, if it is still open, and bring one node into view.
      const reload = async (pick: (flow: FlowType) => unknown) => {
        const { data } = await api.get<FlowType>(
          `${getURL("FLOWS")}/${request.flow_id}`,
        );
        if (useFlowsManagerStore.getState().currentFlowId !== request.flow_id) {
          return;
        }
        applyFlowToCanvas(data, { fitView: false });
        showNode(data, pick(data));
      };
      const { setAssistantProcessing } = useAssistantManagerStore.getState();
      setAssistantProcessing(true);
      try {
        try {
          await saveFlow();
        } catch {
          // The save reports its own error.
          return "notSaved";
        }
        let warning: unknown;
        let componentId: unknown;
        try {
          const { data } = await api.post(
            getURL("AGENTIC_ACTIONS_SCHEDULE"),
            request,
          );
          warning = data?.warning;
          componentId = data?.component_id;
        } catch (error) {
          const outcome = refusalOutcome(error);
          if (outcome === "alreadyScheduled") {
            // The schedule may come from another tab this canvas has not loaded yet: show it.
            await reload(scheduleNodeId).catch(() => undefined);
          }
          return outcome;
        }
        try {
          await reload(() => componentId);
        } catch {
          return "reloadFailed";
        }
        return warning ? "changed" : "done";
      } finally {
        setAssistantProcessing(false);
      }
    },
    [saveFlow, applyFlowToCanvas],
  );
}
