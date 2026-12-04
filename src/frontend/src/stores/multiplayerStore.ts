import { create } from "zustand";
import type {
  MultiplayerSession,
  SessionSnapshot,
} from "@/multiplayer/session";

type MultiplayerState = {
  /** The session of the flow open in the editor, once it has joined. */
  session: MultiplayerSession | null;
  snapshot: SessionSnapshot | null;
  setSession: (session: MultiplayerSession | null) => void;
  setSnapshot: (snapshot: SessionSnapshot | null) => void;
};

const useMultiplayerStore = create<MultiplayerState>((set) => ({
  session: null,
  snapshot: null,
  setSession: (session) => set({ session }),
  setSnapshot: (snapshot) => set({ snapshot }),
}));

/**
 * The live multiplayer session of `flowId`, or null when the editor saves the
 * flow as a whole (no session, or the server has no multiplayer).
 */
export function liveSession(flowId?: string): MultiplayerSession | null {
  const session = useMultiplayerStore.getState().session;
  if (!session?.active) return null;
  if (flowId !== undefined && session.flowId !== flowId) return null;
  return session;
}

export default useMultiplayerStore;
