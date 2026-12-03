import type { UseMutationResult } from "@tanstack/react-query";
import type { useMutationFunctionType } from "@/types/api";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";
import { PLAYGROUND_ARTIFACTS_QUERY_KEY } from "./use-get-playground-artifacts";

interface DeletePlaygroundArtifactParams {
  artifactId: string;
}

/**
 * `DELETE /api/v1/artifacts/{id}` — removes the artifact and every version of
 * it. The route answers 204, so there is no body to return.
 */
export const useDeletePlaygroundArtifact: useMutationFunctionType<
  undefined,
  DeletePlaygroundArtifactParams,
  void,
  Error
> = (options?) => {
  const { mutate, queryClient } = UseRequestProcessor();

  const deleteArtifactFn = async (
    params: DeletePlaygroundArtifactParams,
  ): Promise<void> => {
    await api.delete(`${getURL("ARTIFACTS")}/${params.artifactId}`);
  };

  const mutation: UseMutationResult<
    void,
    Error,
    DeletePlaygroundArtifactParams
  > = mutate(["useDeletePlaygroundArtifact"], deleteArtifactFn, {
    ...options,
    onSettled: (data, error, variables, onMutateResult, context) => {
      queryClient.invalidateQueries({
        queryKey: [PLAYGROUND_ARTIFACTS_QUERY_KEY],
      });
      options?.onSettled?.(data, error, variables, onMutateResult, context);
    },
  });

  return mutation;
};
