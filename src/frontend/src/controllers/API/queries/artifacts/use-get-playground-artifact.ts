import type { PlaygroundArtifactMetadata } from "@/components/core/chatComponents/artifact/playground-artifact.types";
import type { useQueryFunctionType } from "@/types/api";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";

interface GetPlaygroundArtifactParams {
  artifactId: string;
}

/** Shared so the chat card can invalidate the detail an open panel is reading. */
export const getPlaygroundArtifactQueryKey = (artifactId: string) => [
  "useGetPlaygroundArtifact",
  { artifactId },
];

/**
 * Artifact metadata and its full version list (`ArtifactDetail`). The route
 * takes no paging parameters: the version list arrives whole, which keeps the
 * stepper out of a second loading state.
 *
 * Retry policy is the central one (no retry on 4xx, retry 5xx), so no `retry`
 * option here.
 */
export const useGetPlaygroundArtifact: useQueryFunctionType<
  GetPlaygroundArtifactParams,
  PlaygroundArtifactMetadata
> = ({ artifactId }, options) => {
  const { query } = UseRequestProcessor();

  const getArtifactFn = async (): Promise<PlaygroundArtifactMetadata> => {
    const { data } = await api.get<PlaygroundArtifactMetadata>(
      `${getURL("ARTIFACTS")}/${artifactId}`,
    );
    return data;
  };

  return query(
    getPlaygroundArtifactQueryKey(artifactId),
    getArtifactFn,
    options,
  );
};
