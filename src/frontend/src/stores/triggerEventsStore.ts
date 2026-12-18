import { create } from "zustand";

/**
 * A canvas node's "View events" asks the flow page to open its Trigger events
 * section. Nodes render outside the sidebar context in tests, so they ask
 * through here instead of switching the section themselves.
 */
interface TriggerEventsState {
  openRequested: boolean;
  requestOpen: () => void;
  clearOpenRequest: () => void;
}

const useTriggerEventsStore = create<TriggerEventsState>((set) => ({
  openRequested: false,
  requestOpen: () => set({ openRequested: true }),
  clearOpenRequest: () => set({ openRequested: false }),
}));

export default useTriggerEventsStore;
