import { cloneDeep } from "lodash";
import { errorMessage } from "@/components/core/playgroundComponent/chat-view/chat-input/hooks/use-live-voice";
import { api } from "@/controllers/API/api";
import { getURL } from "@/controllers/API/helpers/constants";
import i18n from "@/i18n";
import useAlertStore from "@/stores/alertStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type { VertexBuildTypeAPI } from "@/types/api";
import type { AllNodeType } from "@/types/flow";
import { getConnectedSubgraph } from "@/utils/reactflowUtils";
import { runVoiceClip } from "./run-voice-clip";
import { dataUrlToBlob, useVoiceClipStore } from "./voice-clip-store";

const VOICE_INPUT = "VoiceInput";
const VOICE_OUTPUT = "VoiceOutput";
const VOICE_AGENT = "VoiceAgent";

const typeOf = (node: AllNodeType) => node.data?.type;

/**
 * The Voice Input whose recorded clip a canvas run should send, or null for an
 * ordinary run: no clip recorded, or the run stops before the voice nodes.
 */
export function voiceClipRunFor(
  stopNodeId: string | undefined,
  startNodeId: string | undefined,
): string | null {
  const { nodes, edges } = useFlowStore.getState();
  const clips = useVoiceClipStore.getState().clips;
  const voiceInput = nodes.find(
    (node) => typeOf(node) === VOICE_INPUT && clips[node.id],
  );
  if (!voiceInput) return null;
  if (startNodeId && startNodeId !== voiceInput.id) return null;
  if (stopNodeId) {
    const downstream = getConnectedSubgraph(
      voiceInput.id,
      nodes,
      edges,
      "downstream",
    );
    if (!downstream.nodes.some((node) => node.id === stopNodeId)) return null;
  }
  return voiceInput.id;
}

// The reply as Voice Output (or Voice Agent) produced it in this build.
const replyText = (builds: VertexBuildTypeAPI[] | undefined): string => {
  const data = builds?.at(-1)?.data;
  const message = data?.outputs?.message?.message;
  if (typeof message === "string") return message;
  if (message && typeof message.text === "string") return message.text;
  const result = data?.results?.message as unknown;
  if (result && typeof (result as { text?: unknown }).text === "string") {
    return (result as { text: string }).text;
  }
  return "";
};

/**
 * Runs a voice flow from the canvas with its recorded clip: the clip streams over
 * WebRTC to the voice model (the Voice Input edges animate meanwhile), each handoff
 * runs the flow as an ordinary canvas build with the caller's words in Voice Input,
 * and the model's spoken reply lands on Voice Output as a recording.
 */
export async function runFlowWithVoiceClip({
  voiceInputId,
  stopNodeId,
  session,
}: {
  voiceInputId: string;
  stopNodeId?: string;
  session?: string;
}): Promise<void> {
  const flowStore = useFlowStore.getState();
  const flowId = useFlowsManagerStore.getState().currentFlow?.id;
  const clipUrl = useVoiceClipStore.getState().clips[voiceInputId];
  if (!flowId || !clipUrl) return;
  const clip = dataUrlToBlob(clipUrl);
  const nodes = flowStore.nodes;
  const replyNodeId = (
    nodes.find((node) => typeOf(node) === VOICE_OUTPUT) ??
    nodes.find((node) => typeOf(node) === VOICE_AGENT)
  )?.id;
  const sessionId = session || flowId;

  const { setRunPhase } = useVoiceClipStore.getState();
  flowStore.setIsBuilding(true);
  setRunPhase("sending");
  try {
    const { reply } = await runVoiceClip({
      clip,
      // No server control: the browser answers handoffs through the canvas build,
      // so the run shows on the canvas like any other.
      openSession: async (sdp) => {
        const { data } = await api.post(
          `${getURL("VOICE")}/live/${flowId}/session`,
          { sdp, session_id: sessionId },
        );
        return data.transport.sdp;
      },
      answer: async (question) => {
        setRunPhase("answering");
        useFlowStore.getState().setNode(voiceInputId, (old) => {
          const node = cloneDeep(old);
          const field = node.data.node?.template?.input_value;
          if (field) field.value = question;
          return node;
        });
        await useFlowStore.getState().buildFlow({
          stopNodeId: stopNodeId ?? replyNodeId,
          session,
          skipVoiceClip: true,
        });
        // The answer goes back into the call; what is said is being recorded.
        setRunPhase("replying");
        // The inner build ended its own run; the call is still going.
        useFlowStore.getState().setIsBuilding(true);
        return replyNodeId
          ? replyText(useFlowStore.getState().flowPool[replyNodeId])
          : "";
      },
      onStreaming: (streaming) =>
        useFlowStore
          .getState()
          .updateEdgesRunningByNodes([voiceInputId], streaming),
    });
    if (replyNodeId) {
      await useVoiceClipStore.getState().setReply(replyNodeId, reply);
    }
  } catch (error) {
    useAlertStore.getState().setErrorData({
      title: i18n.t("voiceClip.callFailed"),
      list: [errorMessage(error)],
    });
  } finally {
    void useFlowStore.getState().clearEdgesRunningByNodes();
    useFlowStore.getState().setIsBuilding(false);
    setRunPhase("idle");
  }
}
