import { create } from "zustand";
import type { VoiceTurn } from "@/controllers/API/queries/voice-control/voice-control-api";
import {
  getLocalStorage,
  removeLocalStorage,
  setLocalStorage,
} from "@/utils/local-storage-util";

const DISMISSED_KEY = "langflow-voice-dismissed";
const DISCOVERED_KEY = "langflow-voice-discovered";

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
  /** The person used, hid or read about the assistant, so nothing introduces it again. */
  discovered: boolean;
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
  patch: (
    state: Partial<Omit<VoiceControlState, "dismissed" | "discovered">>,
  ) => void;
  setDismissed: (dismissed: boolean) => void;
  markDiscovered: () => void;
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

/** The choice still holds for this visit when the browser refuses to store it. */
function remember(key: string, on: boolean): void {
  try {
    if (on) setLocalStorage(key, "true");
    else removeLocalStorage(key);
  } catch {
    // Storage is full or blocked.
  }
}

export const useVoiceControlStore = create<VoiceControlState>((set) => ({
  ...SESSION,
  history: [],
  dismissed: getLocalStorage(DISMISSED_KEY) === "true",
  discovered: getLocalStorage(DISCOVERED_KEY) === "true",
  dictating: false,
  patch: (state) => set(state),
  setDismissed: (dismissed) => {
    remember(DISMISSED_KEY, dismissed);
    set({ dismissed });
  },
  markDiscovered: () => {
    remember(DISCOVERED_KEY, true);
    set({ discovered: true });
  },
  reset: (error = null) => set({ ...SESSION, error }),
}));
