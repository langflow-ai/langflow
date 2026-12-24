import { create } from "zustand";
import { getLocalStorage, setLocalStorage } from "@/utils/local-storage-util";

const ENABLED_KEY = "langflow_auto_convert_enabled";
const INTRO_SEEN_KEY = "langflow_auto_convert_intro_seen";

type AutoConvertStoreType = {
  /** Whether new connections may convert between Message, JSON, and Table. */
  enabled: boolean;
  setEnabled: (enabled: boolean) => void;
  /** Whether the user has dismissed the first-time explanation. */
  introSeen: boolean;
  markIntroSeen: () => void;
  /** The connection just made, whose explanation opens by itself. */
  introEdgeId: string | null;
  setIntroEdgeId: (edgeId: string | null) => void;
};

/**
 * Preferences for automatic type conversion. They only decide how new
 * connections are made: the conversion itself is stored on each edge, so a
 * saved flow runs the same way for everyone.
 */
const useAutoConvertStore = create<AutoConvertStoreType>((set) => ({
  enabled: getLocalStorage(ENABLED_KEY) !== "false",
  setEnabled: (enabled) => {
    setLocalStorage(ENABLED_KEY, String(enabled));
    set({ enabled });
  },
  introSeen: getLocalStorage(INTRO_SEEN_KEY) === "true",
  markIntroSeen: () => {
    setLocalStorage(INTRO_SEEN_KEY, "true");
    set({ introSeen: true, introEdgeId: null });
  },
  introEdgeId: null,
  setIntroEdgeId: (introEdgeId) => set({ introEdgeId }),
}));

export default useAutoConvertStore;
