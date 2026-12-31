import type { VoiceSessionContext } from "@/controllers/API/queries/voice-control/voice-control-api";
import useFlowStore from "@/stores/flowStore";
import { openFlowId } from "./flow-canvas";

/** Where the person is now, for the model that decides the actions. */
export function voiceContext(): VoiceSessionContext {
  const { currentFlow } = useFlowStore.getState();
  return {
    path: window.location.pathname.slice(0, 300),
    ...(openFlowId() && {
      flow_id: currentFlow?.id,
      flow_name: currentFlow?.name.slice(0, 300),
    }),
  };
}
