import type { UseQueryResult } from "@tanstack/react-query";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";
import type { AgentHistoryMessage } from "./types";

const CONVERSATIONS_LIMIT = 50;
const HISTORY_LIMIT = 200;

export const agentConversationsKey = (agentId: string) => [
  "useGetAgentConversations",
  agentId,
];

export const agentHistoryKey = (agentId: string, sessionId: string) => [
  "useGetAgentHistory",
  agentId,
  sessionId,
];

/** Session ids that already hold messages for this agent (most recent first). */
export function useGetAgentConversations(
  agentId: string | undefined,
): UseQueryResult<string[]> {
  const { query } = UseRequestProcessor();
  const getConversations = async (): Promise<string[]> => {
    const { data } = await api.get<string[]>(`${getURL("MESSAGES")}/sessions`, {
      params: { flow_id: agentId, limit: CONVERSATIONS_LIMIT },
    });
    return data;
  };
  return query(agentConversationsKey(agentId ?? ""), getConversations, {
    enabled: !!agentId,
    refetchOnWindowFocus: false,
  }) as UseQueryResult<string[]>;
}

export function useGetAgentHistory(
  agentId: string | undefined,
  sessionId: string | undefined,
): UseQueryResult<AgentHistoryMessage[]> {
  const { query } = UseRequestProcessor();
  const getHistory = async (): Promise<AgentHistoryMessage[]> => {
    const { data } = await api.get<AgentHistoryMessage[]>(getURL("MESSAGES"), {
      params: {
        flow_id: agentId,
        session_id: sessionId,
        order: "ASC",
        limit: HISTORY_LIMIT,
      },
    });
    return data;
  };
  return query(agentHistoryKey(agentId ?? "", sessionId ?? ""), getHistory, {
    enabled: !!agentId && !!sessionId,
    refetchOnWindowFocus: false,
  }) as UseQueryResult<AgentHistoryMessage[]>;
}
