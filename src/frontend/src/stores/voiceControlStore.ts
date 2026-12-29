import { create } from "zustand";
import type { VoiceTurn } from "@/controllers/API/queries/voice-control/voice-control-api";
import {
  getLocalStorage,
  removeLocalStorage,
  setLocalStorage,
} from "@/utils/local-storage-util";

const DISMISSED_KEY = "langflow-voice-dismissed";

export type VoiceErrorCode =
  | "insecure"
  | "mic_denied"
  | "no_microphone"
  | "key_refused"
  | "no_access"
  | "rate_limited"
  | "blocked"
  | "lost"
  | "failed";

export type VoiceReview = {
  id: number;
  /** What approving does, in the words of the control or of the tool. */
  action: string;
  shownAt: number;
};

export type VoiceStatus = "idle" | "connecting" | "live";

type VoiceControlState = {
  status: VoiceStatus;
  /** The backend is deciding or a tool is running. */
  working: boolean;
  speaking: boolean;
  /** The person hid the assistant; the header button brings it back. */
  dismissed: boolean;
  /** Dictation in the playground has the microphone. */
  dictating: boolean;
  userText: string;
  assistantText: string;
  /** Translation key of the step that is running. */
  activity: string | null;
  review: VoiceReview | null;
  error: VoiceErrorCode | null;
  cursor: { x: number; y: number } | null;
  /** Earlier turns of this page visit, given to the next conversation. */
  history: VoiceTurn[];
  patch: (state: Partial<Omit<VoiceControlState, "dismissed">>) => void;
  setDismissed: (dismissed: boolean) => void;
  reset: (error?: VoiceErrorCode | null) => void;
};

const SESSION = {
  status: "idle",
  working: false,
  speaking: false,
  userText: "",
  assistantText: "",
  activity: null,
  review: null,
  error: null,
  cursor: null,
} satisfies Partial<VoiceControlState>;

export const useVoiceControlStore = create<VoiceControlState>((set) => ({
  ...SESSION,
  history: [],
  dismissed: getLocalStorage(DISMISSED_KEY) === "true",
  dictating: false,
  patch: (state) => set(state),
  setDismissed: (dismissed) => {
    if (dismissed) setLocalStorage(DISMISSED_KEY, "true");
    else removeLocalStorage(DISMISSED_KEY);
    set({ dismissed });
  },
  reset: (error = null) => set({ ...SESSION, error }),
}));
