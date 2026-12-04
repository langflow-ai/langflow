import { api } from "@/controllers/API/api";
import { getURL } from "@/controllers/API/helpers/constants";
import { UseRequestProcessor } from "@/controllers/API/services/request-processor";
import useAuthStore from "@/stores/authStore";

type FlowShare = {
  id: string;
  scope: "user" | "team" | "public" | "private";
  target_id: string | null;
  target_name?: string | null;
};

export function useGetFlowShares(flowId: string | undefined) {
  const { query } = UseRequestProcessor();
  const viewerId = useAuthStore((state) => state.userData?.id);
  return query(
    ["useGetFlowShares", flowId, viewerId],
    async (): Promise<FlowShare[]> => {
      const { data } = await api.get<FlowShare[]>(getURL("AUTHZ_SHARES"), {
        params: { resource_type: "flow", resource_id: flowId, limit: 200 },
      });
      return data;
    },
    { enabled: Boolean(flowId), retry: 1 },
  );
}
