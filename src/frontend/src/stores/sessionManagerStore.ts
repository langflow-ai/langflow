import { create } from "zustand";
import type {
  SessionInfo,
  SessionManagerStoreType,
} from "@/types/zustand/sessionManager";

const LOCAL_SESSIONS_KEY = (flowId: string) =>
  `langflow_local_sessions_${flowId}`;

function loadLocalSessions(flowId: string): string[] {
  try {
    const stored = window.sessionStorage.getItem(LOCAL_SESSIONS_KEY(flowId));
    return stored ? (JSON.parse(stored) as string[]) : [];
  } catch {
    // silently ignore storage errors
    return [];
  }
}

function saveLocalSessions(flowId: string, sessions: SessionInfo[]) {
  try {
    const localIds = sessions.filter((s) => s.isLocal).map((s) => s.id);
    window.sessionStorage.setItem(
      LOCAL_SESSIONS_KEY(flowId),
      JSON.stringify(localIds),
    );
  } catch {
    // silently ignore storage errors
  }
}

export const useSessionManagerStore = create<SessionManagerStoreType>(
  (set, get) => ({
    flowId: undefined,
    activeSessionId: undefined,
    sessions: [],
    showApiSessions: false,

    initialize: (flowId: string) => {
      const current = get();
      if (current.flowId === flowId) return;
      // Load local sessions from sessionStorage
      const localIds = loadLocalSessions(flowId);
      const localSessions: SessionInfo[] = localIds.map((id) => ({
        id,
        isLocal: true,
      }));
      set({
        flowId,
        activeSessionId: flowId,
        sessions: localSessions,
      });
    },

    setActiveSessionId: (sessionId: string) => {
      set({ activeSessionId: sessionId });
    },

    // New sessions go first: the server lists sessions newest first and older
    // pages are appended below.
    addSession: (session: SessionInfo) => {
      const { sessions, flowId } = get();
      if (sessions.some((s) => s.id === session.id)) return;
      const updated = [session, ...sessions];
      set({ sessions: updated });
      if (flowId) saveLocalSessions(flowId, updated);
    },

    removeSession: (sessionId: string) => {
      const { sessions, activeSessionId, flowId } = get();
      const updated = sessions.filter((s) => s.id !== sessionId);
      const newState: Partial<SessionManagerStoreType> = { sessions: updated };
      if (activeSessionId === sessionId) {
        newState.activeSessionId = flowId;
      }
      set(newState);
      if (flowId) saveLocalSessions(flowId, updated);
    },

    renameSession: (oldId: string, newId: string) => {
      const { sessions, activeSessionId, flowId } = get();
      const updated = sessions.map((s) =>
        s.id === oldId ? { ...s, id: newId } : s,
      );
      const newState: Partial<SessionManagerStoreType> = { sessions: updated };
      if (activeSessionId === oldId) {
        newState.activeSessionId = newId;
      }
      set(newState);
      if (flowId) saveLocalSessions(flowId, updated);
    },

    // `serverSessionIds` is every page loaded so far, newest first. Known
    // sessions keep their positions, so rows never move under the user. A new
    // server id goes right below the known id before it in server order, or
    // above the saved sessions if none precedes it (a new newest session lands
    // on top, an older page at the bottom; the first sync is server order).
    syncFromServer: (serverSessions: SessionInfo[] | string[]) => {
      const normalizedSessions: SessionInfo[] = serverSessions.map((session) =>
        typeof session === "string" ? { id: session, isLocal: false } : session,
      );
      const { sessions, flowId, activeSessionId } = get();
      const known = new Set(sessions.map((s) => s.id));
      const serverSet = new Set(
        normalizedSessions.map((session) => session.id),
      );

      let newOnTop: string[] = [];
      const newAfter = new Map<string, string[]>();
      let previousKnown: string | undefined;
      for (const { id } of normalizedSessions) {
        // Skip the flowId itself — it's the default session, not in the list
        if (id === flowId) continue;
        if (known.has(id)) {
          previousKnown = id;
        } else if (previousKnown === undefined) {
          newOnTop.push(id);
        } else {
          const group = newAfter.get(previousKnown);
          if (group) group.push(id);
          else newAfter.set(previousKnown, [id]);
        }
      }
      const serverById = new Map(
        normalizedSessions.map((session) => [session.id, session]),
      );
      const fromServer = (ids: string[] = []): SessionInfo[] =>
        ids.map((id) => ({
          id,
          isLocal: false,
          ...(serverById.get(id)?.source
            ? { source: serverById.get(id)?.source }
            : {}),
        }));

      const merged: SessionInfo[] = [];
      for (const s of sessions) {
        if (serverSet.has(s.id)) {
          merged.push(...fromServer(newOnTop));
          newOnTop = [];
          // Promote: was local, now on server
          merged.push({
            id: s.id,
            isLocal: false,
            ...(serverById.get(s.id)?.source
              ? { source: serverById.get(s.id)?.source }
              : {}),
          });
          merged.push(...fromServer(newAfter.get(s.id)));
        } else if (s.isLocal || s.id === activeSessionId) {
          // Still local-only, or open in the chat — keep
          merged.push(s);
        }
        // Otherwise it was deleted, or newer sessions pushed it onto a page
        // that is not loaded — drop it
      }
      merged.push(...fromServer(newOnTop));

      set({ sessions: merged });
      if (flowId) saveLocalSessions(flowId, merged);
    },
    setShowApiSessions: (show: boolean) => set({ showApiSessions: show }),

    getOrderedSessionIds: () => {
      const { flowId, sessions, showApiSessions, activeSessionId } = get();
      const ids: string[] = [];
      if (flowId) ids.push(flowId);
      for (const s of sessions) {
        if (
          s.id !== flowId &&
          (showApiSessions || s.source !== "api" || s.id === activeSessionId)
        ) {
          ids.push(s.id);
        }
      }
      return ids;
    },

    reset: () => {
      set({
        flowId: undefined,
        activeSessionId: undefined,
        sessions: [],
        showApiSessions: false,
      });
    },
  }),
);
