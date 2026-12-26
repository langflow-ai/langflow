import type { ProviderAccount } from "@/pages/MainPage/pages/deploymentsPage/types";
import type { useMutationFunctionType } from "@/types/api";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";

export interface ProviderAccountCreateRequest {
  name: string;
  provider_key: string;
  provider_data: {
    /** Required by watsonx Orchestrate. Fly.io uses its public API by default. */
    url?: string;
    api_key: string;
    /** Fly.io only. */
    org_slug?: string;
  };
}

export const usePostProviderAccount: useMutationFunctionType<
  undefined,
  ProviderAccountCreateRequest,
  ProviderAccount
> = (options?) => {
  const { mutate, queryClient } = UseRequestProcessor();

  const fn = async (
    payload: ProviderAccountCreateRequest,
  ): Promise<ProviderAccount> => {
    const res = await api.post<ProviderAccount>(
      `${getURL("DEPLOYMENT_PROVIDER_ACCOUNTS")}`,
      payload,
    );
    return res.data;
  };

  return mutate(["usePostProviderAccount"], fn, {
    ...options,
    retry: 0,
    onSuccess: () => {
      return queryClient.refetchQueries({
        queryKey: ["useGetProviderAccounts"],
      });
    },
  });
};
