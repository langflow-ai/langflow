import { useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { getPlaygroundArtifactQueryKey } from "@/controllers/API/queries/artifacts";
import type { PlaygroundArtifactContent } from "@/types/chat";
import type { PlaygroundArtifactMetadata } from "../playground-artifact.types";

/**
 * Keeps the cached artifact detail in step with the transcript.
 *
 * A re-run publishes a new version and streams a new card for it, but the
 * detail query is keyed on the artifact id alone, so an already open panel kept
 * reading the version list fetched the first time and showed a total that was
 * one short ("v2 of 1", with both arrows dead). Invalidating here refetches the
 * list for every reader of that artifact, including the open panel.
 *
 * Only a card naming a version the cached list does not have triggers a
 * refetch, so mounting a transcript does not refetch once per card, and a
 * version list with gaps (a deleted version) is not mistaken for a stale one.
 */
export function useSyncPlaygroundArtifactVersions(
  artifact: PlaygroundArtifactContent,
): void {
  const queryClient = useQueryClient();
  const artifactId = artifact.artifact_id;
  const version = artifact.version;

  useEffect(() => {
    if (!artifactId) return;
    const queryKey = getPlaygroundArtifactQueryKey(artifactId);
    const cached =
      queryClient.getQueryData<PlaygroundArtifactMetadata>(queryKey);
    if (cached === undefined) return;
    if (cached.versions.some((entry) => entry.version === version)) return;
    queryClient.invalidateQueries({ queryKey });
  }, [artifactId, version, queryClient]);
}
