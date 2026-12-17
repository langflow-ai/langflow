import { useRef } from "react";
import { BuildStatus } from "@/constants/enums";
import i18n from "@/i18n";
import useFlowStore from "@/stores/flowStore";
import type { VertexBuildTypeAPI } from "@/types/api";
import { base64ToFloat32Array } from "../helpers/utils";

type VoiceBuildEvent = {
  event: string;
  data?: {
    id?: string;
    build_data?: VertexBuildTypeAPI;
    properties?: { source?: { id?: string } };
  };
  vertex_id?: string;
  run_id?: string;
};

// Only reset nodes started by this voice turn. A disconnect is not a successful result.
export function useVoiceBuildStatus(flowId: string) {
  const active = useRef<{ flowId: string; pending: Set<string> } | null>(null);

  function finishBuild() {
    const turn = active.current;
    active.current = null;
    const state = useFlowStore.getState();
    if (!turn || state.currentFlow?.id !== turn.flowId || state.buildingFlowId)
      return;
    if (turn.pending.size) {
      state.updateBuildStatus([...turn.pending], BuildStatus.INACTIVE);
    }
    state.setIsBuilding(false);
    state.clearEdgesRunningByNodes();
  }

  function onBuildEvent({ event, data, vertex_id, run_id }: VoiceBuildEvent) {
    const state = useFlowStore.getState();
    if (state.currentFlow?.id !== flowId || state.buildingFlowId) return;
    switch (event) {
      case "start":
      case "build_start":
      case "start_vertex": {
        if (!active.current) {
          active.current = { flowId, pending: new Set() };
          state.setIsBuilding(true);
        }
        // The first build_start is for the whole flow. Subsequent ones identify a vertex.
        const id = data?.id ?? vertex_id;
        if (id) {
          active.current.pending.add(id);
          state.updateBuildStatus([id], BuildStatus.BUILDING);
          state.updateEdgesRunningByNodes([id], true);
        }
        break;
      }
      case "build_end": {
        // Tool calls have no end_vertex. Their finally block emits build_end even after an error.
        const id = data?.id;
        if (!id || !active.current?.pending.delete(id)) break;
        if (state.flowBuildStatus[id]?.status !== BuildStatus.ERROR) {
          state.updateBuildStatus([id], BuildStatus.BUILT);
        }
        state.updateEdgesRunningByNodes([id], false);
        break;
      }
      case "end_vertex": {
        const result = data?.build_data;
        const id = result?.id ?? vertex_id;
        if (!result || !id) break;
        active.current?.pending.delete(id);
        state.updateBuildStatus(
          [id],
          result.valid ? BuildStatus.BUILT : BuildStatus.ERROR,
        );
        state.addDataToFlowPool(
          { ...result, id, run_id: result.run_id ?? run_id },
          id,
        );
        state.updateEdgesRunningByNodes([id], false);
        break;
      }
      case "error": {
        const id = data?.properties?.source?.id ?? vertex_id;
        if (id) {
          active.current?.pending.delete(id);
          state.updateBuildStatus([id], BuildStatus.ERROR);
        }
        finishBuild();
        break;
      }
      case "human_input_required":
      case "end":
        finishBuild();
        break;
    }
  }

  return { onBuildEvent, finishBuild };
}

export const useHandleWebsocketMessage = (
  event: MessageEvent,
  interruptPlayback: () => void,
  audioContextRef: React.MutableRefObject<AudioContext | null>,
  audioQueueRef: React.MutableRefObject<AudioBuffer[]>,
  isPlayingRef: React.MutableRefObject<boolean>,
  playNextAudioChunk: () => void,
  onBuildEvent: (event: VoiceBuildEvent) => void,
  setMessage: React.Dispatch<React.SetStateAction<string>>,
  setStatus: React.Dispatch<React.SetStateAction<string>>,
  messagesStore,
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

    case "flow.build.progress":
      if (data.data?.event === "add_message") {
        messagesStore.addMessage(data.data.data);
      } else if (data.data?.event) {
        onBuildEvent(data.data);
      }
      break;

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
