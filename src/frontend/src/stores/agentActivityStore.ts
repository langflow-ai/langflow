import { create } from "zustand";

// How long a component keeps the agent mark after the agent last changed it.
export const AGENT_TOUCH_MS = 3000;

type AgentActivityState = {
  touchedNodeIds: Record<string, true>;
  markTouched: (nodeIds: string[]) => void;
  clearTouched: () => void;
};

const fadeTimers = new Map<string, ReturnType<typeof setTimeout>>();

const without = (ids: Record<string, true>, nodeId: string) =>
  Object.fromEntries(Object.entries(ids).filter(([id]) => id !== nodeId));

export const useAgentActivityStore = create<AgentActivityState>((set) => ({
  touchedNodeIds: {},
  markTouched: (nodeIds) => {
    if (nodeIds.length === 0) return;
    set((state) => {
      const next = { ...state.touchedNodeIds };
      for (const id of nodeIds) next[id] = true;
      return { touchedNodeIds: next };
    });
    for (const id of nodeIds) {
      clearTimeout(fadeTimers.get(id));
      fadeTimers.set(
        id,
        setTimeout(() => {
          fadeTimers.delete(id);
          set((state) => ({
            touchedNodeIds: without(state.touchedNodeIds, id),
          }));
        }, AGENT_TOUCH_MS),
      );
    }
  },
  clearTouched: () => {
    for (const timer of fadeTimers.values()) clearTimeout(timer);
    fadeTimers.clear();
    set({ touchedNodeIds: {} });
  },
}));
