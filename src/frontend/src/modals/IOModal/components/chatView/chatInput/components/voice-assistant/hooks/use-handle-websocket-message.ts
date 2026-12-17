import { useRef } from "react";
import { BuildStatus } from "@/constants/enums";
import i18n from "@/i18n";
import useFlowStore from "@/stores/flowStore";
import type { VertexBuildTypeAPI } from "@/types/api";
import { base64ToFloat32Array } from "../helpers/utils";

// A socket can close before the final build event arrives. Only reset a build this
// voice session started, never a new canvas build or a different flow.
export function useVoiceBuildStatus(flowId: string) {
  const activeFlow = useRef<string | null>(null);

  return (building: boolean) => {
    const state = useFlowStore.getState();
    if (building) {
      if (state.currentFlow?.id !== flowId || state.buildingFlowId) return;
      activeFlow.current = flowId;
      state.setIsBuilding(true);
      return;
    }
    const startedFor = activeFlow.current;
    activeFlow.current = null;
    if (
      !startedFor ||
      state.currentFlow?.id !== startedFor ||
      state.buildingFlowId
    )
      return;
    state.setIsBuilding(false);
    state.revertBuiltStatusFromBuilding();
    state.clearEdgesRunningByNodes();
  };
}

export const useHandleWebsocketMessage = (
  event: MessageEvent,
  interruptPlayback: () => void,
  audioContextRef: React.MutableRefObject<AudioContext | null>,
  audioQueueRef: React.MutableRefObject<AudioBuffer[]>,
  isPlayingRef: React.MutableRefObject<boolean>,
  playNextAudioChunk: () => void,
  setIsBuilding: (isBuilding: boolean) => void,
  setMessage: React.Dispatch<React.SetStateAction<string>>,
  edges,
  setStatus: React.Dispatch<React.SetStateAction<string>>,
  messagesStore,
  setEdges,
  addDataToFlowPool: (data: VertexBuildTypeAPI, nodeId: string) => void,
  updateEdgesRunningByNodes: (nodeIds: string[], isRunning: boolean) => void,
  updateBuildStatus: (nodeIds: string[], status: BuildStatus) => void,
  showPlaybackError: (message: string) => void,
  showErrorAlert: (title: string, list: string[]) => void,
) => {
  const data = JSON.parse(event.data);

  switch (data.type) {
    case "response.content_part.added":
      if (data.part?.type === "text" && data.part.text) {
        setMessage((prev) => prev + data.part.text);
      }
      break;

    case "response.done":
      if (data.response?.status_details?.error?.code) {
        const errorCode =
          data.response?.status_details?.error?.code?.replaceAll("_", " ");
        setStatus(`API key error: ${errorCode}`);
        showErrorAlert("API key error: " + errorCode, [
          i18n.t("voiceAssistant.apiKeyError"),
        ]);
      }
      break;

    case "response.cancelled":
      interruptPlayback();
      break;

    case "response.audio.delta":
      if (data.delta && audioContextRef.current) {
        try {
          const float32Data = base64ToFloat32Array(data.delta);
          const audioBuffer = audioContextRef.current.createBuffer(
            2,
            float32Data.length,
            24000,
          );
          audioBuffer.copyToChannel(float32Data, 0);
          audioBuffer.copyToChannel(float32Data, 1);
          audioQueueRef.current.push(audioBuffer);
          if (!isPlayingRef.current) {
            playNextAudioChunk();
          }
        } catch (error) {
          console.error("Error processing audio response:", error);
        }
      }
      break;

    case "flow.build.progress": {
      const buildData = data.data;
      switch (buildData.event) {
        case "start":
          setIsBuilding(true);
          break;

        case "start_vertex": {
          updateBuildStatus([buildData.vertex_id], BuildStatus.BUILDING);
          const newEdges = edges.map((edge) => {
            if (buildData.vertex_id === edge.data?.targetHandle?.id) {
              edge.animated = true;
              edge.className = "running";
            }
            return edge;
          });
          setEdges(newEdges);
          break;
        }

        case "end_vertex":
          updateBuildStatus([buildData.vertex_id], BuildStatus.BUILT);
          addDataToFlowPool(
            {
              ...buildData.data.build_data,
              run_id: buildData.run_id,
              id: buildData.vertex_id,
              valid: true,
            },
            buildData.vertex_id,
          );
          updateEdgesRunningByNodes([buildData.vertex_id], false);
          break;

        case "error":
          updateBuildStatus([buildData.vertex_id], BuildStatus.ERROR);
          updateEdgesRunningByNodes([buildData.vertex_id], false);
          break;

        case "end":
          setIsBuilding(false);
          break;

        case "add_message":
          messagesStore.addMessage(buildData.data);
          break;
      }
      break;
    }

    case "error": {
      const detail =
        typeof data.error === "string" ? data.error : data.error?.message;
      const message =
        typeof detail === "string" && detail
          ? detail
          : i18n.t("voiceAssistant.connectionError");

      if (data.code === "speech_generation_failed") {
        showPlaybackError(message);
      } else if (
        data.code === "api_key_missing" ||
        message.toLowerCase().includes("api key")
      ) {
        setStatus("Error: API key is missing");
        showErrorAlert("API key not valid", [
          i18n.t("voiceAssistant.apiKeyError"),
        ]);
      } else if (message === "Cancellation failed: no active response found") {
        interruptPlayback();
      } else {
        setStatus("Error: " + message);
      }
      break;
    }
  }
};
