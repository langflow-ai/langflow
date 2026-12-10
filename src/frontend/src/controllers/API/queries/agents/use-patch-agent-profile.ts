import type { UseMutationResult } from "@tanstack/react-query";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";
import type { Agent, AgentProfileUpdate } from "./types";
import { AGENTS_QUERY_KEY } from "./use-get-agents";

interface PatchAgentProfileVariables {
  agentId: string;
  profile: AgentProfileUpdate;
}

export function usePatchAgentProfile(): UseMutationResult<
  Agent,
  unknown,
  PatchAgentProfileVariables
> {
  const { mutate, queryClient } = UseRequestProcessor();
  const patchProfile = async ({
    agentId,
    profile,
  }: PatchAgentProfileVariables): Promise<Agent> => {
    const { data } = await api.patch<Agent>(
      `${getURL("AGENTS")}/${agentId}/profile`,
      profile,
    );
    return data;
  };
  return mutate(["usePatchAgentProfile"], patchProfile, {
    onSettled: () =>
      queryClient.invalidateQueries({ queryKey: AGENTS_QUERY_KEY }),
  }) as UseMutationResult<Agent, unknown, PatchAgentProfileVariables>;
}
