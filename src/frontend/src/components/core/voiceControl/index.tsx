import { useVoiceAvailable } from "./use-voice-available";
import { VoiceWidget } from "./VoiceWidget";

export function VoiceControl() {
  return useVoiceAvailable() ? <VoiceWidget /> : null;
}
