import { useGetVoiceStatus } from "@/controllers/API/queries/voice-control/use-get-voice-status";
import { useUtilityStore } from "@/stores/utilityStore";

/** The operator allows the assistant and the user turned a voice model on. */
export function useVoiceAvailable(): boolean {
  const enabled = useUtilityStore((state) => state.voiceControlEnabled);
  const { data } = useGetVoiceStatus({ enabled, retry: false });
  return enabled && !!data?.model;
}
