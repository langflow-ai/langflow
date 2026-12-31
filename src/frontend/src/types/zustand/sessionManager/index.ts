export type SessionSource = "api" | "playground";

export interface SessionInfo {
  id: string;
  isLocal: boolean;
  source?: SessionSource;
}

export type SessionManagerStoreType = {
  // State
  flowId: string | undefined;
  activeSessionId: string | undefined;
  sessions: SessionInfo[];
  showApiSessions: boolean;

  // Actions (pure state transitions — no side effects)
  initialize: (flowId: string) => void;
  setActiveSessionId: (sessionId: string) => void;
  addSession: (session: SessionInfo) => void;
  removeSession: (sessionId: string) => void;
  renameSession: (oldId: string, newId: string) => void;
  syncFromServer: (serverSessions: SessionInfo[] | string[]) => void;
  setShowApiSessions: (show: boolean) => void;
  getOrderedSessionIds: () => string[];
  reset: () => void;
};
