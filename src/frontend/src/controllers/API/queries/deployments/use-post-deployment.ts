import type { useMutationFunctionType } from "@/types/api";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";

export interface DeploymentConnectionCredential {
  key: string;
  value: string;
  source: "raw" | "variable";
}

export interface DeploymentConnectionPayload {
  app_id: string;
  credentials: DeploymentConnectionCredential[];
}

export interface DeploymentCreateFlowItem {
  flow_version_id: string;
  app_ids: string[];
  tool_display_name?: string;
}

export interface DeploymentCreateUpsertToolItem {
  tool_id: string;
  add_app_ids: string[];
}

export interface DeploymentCreateProviderData {
  display_name: string;
  llm: string;
  connections: DeploymentConnectionPayload[];
  add_flows: DeploymentCreateFlowItem[];
  upsert_tools?: DeploymentCreateUpsertToolItem[];
  existing_agent_id?: string;
}

export interface DeploymentCreateRequest {
  provider_id: string;
  project_id?: string;
  description: string;
  type: string;
  provider_data: DeploymentCreateProviderData;
}

/** Fly.io takes the flow versions to serve and nothing else. */
export interface FlyDeploymentCreateRequest {
  provider_id: string;
  project_id?: string;
  description: string;
  type: string;
  provider_data: {
    display_name: string;
    flow_version_ids: string[];
    region?: string;
  };
}

export type AnyDeploymentCreateRequest =
  | DeploymentCreateRequest
  | FlyDeploymentCreateRequest;

export const usePostDeployment: useMutationFunctionType<
  undefined,
  AnyDeploymentCreateRequest
> = (options?) => {
  const { mutate, queryClient } = UseRequestProcessor();

  const fn = async (payload: AnyDeploymentCreateRequest) => {
    const res = await api.post(`${getURL("DEPLOYMENTS")}`, payload);
    return res.data;
  };

  return mutate(["usePostDeployment"], fn, {
    // Creating a deployment is not idempotent: a retry after a lost response
    // would provision a second one.
    retry: false,
    ...options,
    onSuccess: () => {
      return queryClient.refetchQueries({ queryKey: ["useGetDeployments"] });
    },
  });
};
