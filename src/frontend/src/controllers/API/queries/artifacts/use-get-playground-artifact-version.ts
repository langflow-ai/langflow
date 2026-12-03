import type { PlaygroundArtifactVersion } from "@/components/core/chatComponents/artifact/playground-artifact.types";
import type { useQueryFunctionType } from "@/types/api";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";

interface GetPlaygroundArtifactVersionParams {
  artifactId: string;
  version: number;
}

/**
 * One version's content. Retry policy is the central one.
 *
 * The previous data is kept on screen while the next version loads, so stepping
 * through versions does not blank the panel body into a skeleton. The panel
 * reads this query from one hook instance whose `artifactId` changes when the
 * open artifact changes, so the placeholder is scoped to the same artifact:
 * a plain `keepPreviousData` would render artifact A's body under artifact B's
 * header. `artifact_id` is the API's canonical lowercase UUID string, which is
 * what the chat card carries too.
 */
export const useGetPlaygroundArtifactVersion: useQueryFunctionType<
  GetPlaygroundArtifactVersionParams,
  PlaygroundArtifactVersion
> = ({ artifactId, version }, options) => {
  const { query } = UseRequestProcessor();

  const getArtifactVersionFn = async (): Promise<PlaygroundArtifactVersion> => {
    const { data } = await api.get<PlaygroundArtifactVersion>(
      `${getURL("ARTIFACTS")}/${artifactId}/versions/${version}`,
    );
    return data;
  };

  const keepSameArtifactData = (previous: unknown): unknown => {
    const previousVersion = previous as PlaygroundArtifactVersion | undefined;
    return previousVersion?.artifact_id === artifactId
      ? previousVersion
      : undefined;
  };

  return query(
    ["useGetPlaygroundArtifactVersion", { artifactId, version }],
    getArtifactVersionFn,
    { placeholderData: keepSameArtifactData, ...options },
  );
};
