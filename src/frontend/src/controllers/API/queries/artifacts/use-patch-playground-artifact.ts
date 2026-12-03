import type { UseMutationResult } from "@tanstack/react-query";
import type { PlaygroundArtifactInfo } from "@/components/core/chatComponents/artifact/playground-artifact.types";
import type { useMutationFunctionType } from "@/types/api";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";
import { getPlaygroundArtifactQueryKey } from "./use-get-playground-artifact";
import { PLAYGROUND_ARTIFACTS_QUERY_KEY } from "./use-get-playground-artifacts";

interface PatchPlaygroundArtifactParams {
  artifactId: string;
  title: string;
}

/**
 * `PATCH /api/v1/artifacts/{id}` — title is the only mutable field; content
 * arrives as a new version. Both the gallery pages and an open viewer's detail
 * are invalidated so the new title shows wherever it is on screen.
 */
export const usePatchPlaygroundArtifact: useMutationFunctionType<
  undefined,
  PatchPlaygroundArtifactParams,
  PlaygroundArtifactInfo,
  Error
> = (options?) => {
  const { mutate, queryClient } = UseRequestProcessor();

  const patchArtifactFn = async (
    params: PatchPlaygroundArtifactParams,
  ): Promise<PlaygroundArtifactInfo> => {
    const { data } = await api.patch<PlaygroundArtifactInfo>(
      `${getURL("ARTIFACTS")}/${params.artifactId}`,
      { title: params.title },
    );
    return data;
  };

  const mutation: UseMutationResult<
    PlaygroundArtifactInfo,
    Error,
    PatchPlaygroundArtifactParams
  > = mutate(["usePatchPlaygroundArtifact"], patchArtifactFn, {
    ...options,
    onSettled: (data, error, variables, onMutateResult, context) => {
      queryClient.invalidateQueries({
        queryKey: [PLAYGROUND_ARTIFACTS_QUERY_KEY],
      });
      queryClient.invalidateQueries({
        queryKey: getPlaygroundArtifactQueryKey(variables.artifactId),
      });
      options?.onSettled?.(data, error, variables, onMutateResult, context);
    },
  });

  return mutation;
};
