import { create } from "zustand";
import { ENABLE_NEW_SIDEBAR } from "@/customization/feature-flags";
import useTriggerEventsStore from "./triggerEventsStore";

/**
 * Which trigger's events drawer is open, and on which event. A trigger node's
 * body and its header badge are separate components, and the drawer lives
 * with the badge, so the body opens it through this store.
 *
 * It also remembers the captures this tab started. Only those open the drawer
 * on their own when an event arrives; another tab that watched the same
 * capture gets a notice instead.
 */
interface TriggerInspectorState {
  triggerId: string | null;
  /** The event to select, or null for the newest. */
  eventId: string | null;
  startedCaptureIds: readonly string[];
  open: (triggerId: string, eventId?: string | null) => void;
  close: () => void;
  markCaptureStarted: (captureId: string) => void;
  /** Whether this tab started the capture. Forgets it, so it answers true once. */
  takeCaptureStarted: (captureId: string) => boolean;
}

export const useTriggerInspectorStore = create<TriggerInspectorState>(
  (set, get) => ({
    triggerId: null,
    eventId: null,
    startedCaptureIds: [],
    open: (triggerId, eventId = null) => set({ triggerId, eventId }),
    close: () => set({ triggerId: null, eventId: null }),
    markCaptureStarted: (captureId) => {
      const started = get().startedCaptureIds;
      if (!started.includes(captureId)) {
        set({ startedCaptureIds: [...started, captureId] });
      }
    },
    takeCaptureStarted: (captureId) => {
      const started = get().startedCaptureIds;
      if (!started.includes(captureId)) return false;
      set({ startedCaptureIds: started.filter((id) => id !== captureId) });
      return true;
    },
  }),
);

/** View Events opens the sidebar when available. Samples stay on the canvas. */
export function openTriggerEvents(triggerId: string) {
  if (ENABLE_NEW_SIDEBAR) {
    useTriggerEventsStore.getState().requestOpen();
  } else {
    useTriggerInspectorStore.getState().open(triggerId);
  }
}

export default useTriggerInspectorStore;
