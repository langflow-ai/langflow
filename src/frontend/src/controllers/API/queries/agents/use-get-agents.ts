import type { UseQueryResult } from "@tanstack/react-query";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";
import type { Agent } from "./types";

export const AGENTS_QUERY_KEY = ["useGetAgents"];

export function useGetAgents({
  includeHidden = false,
}: {
  includeHidden?: boolean;
} = {}): UseQueryResult<Agent[]> {
  const { query } = UseRequestProcessor();
  const getAgents = async (): Promise<Agent[]> => {
    const { data } = await api.get<Agent[]>(getURL("AGENTS"), {
      params: includeHidden ? { include_hidden: true } : undefined,
    });
    return data;
  };
  // Prefix key: invalidating AGENTS_QUERY_KEY refreshes both variants.
  return query([...AGENTS_QUERY_KEY, includeHidden], getAgents, {
    refetchOnWindowFocus: false,
  }) as UseQueryResult<Agent[]>;
}
