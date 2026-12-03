import type { PlaygroundArtifactList } from "@/components/core/chatComponents/artifact/playground-artifact.types";
import buildQueryStringUrl from "@/controllers/utils/create-query-param-string";
import type { useQueryFunctionType } from "@/types/api";
import type { PlaygroundArtifactKind } from "@/types/chat";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";

interface GetPlaygroundArtifactsParams {
  /** 1..MAX_ARTIFACT_PAGE_SIZE (100) server-side; the route defaults to 50. */
  limit?: number;
  offset?: number;
  search?: string;
  kind?: PlaygroundArtifactKind;
  flow_id?: string;
}

/** Shared so a rename or a delete can invalidate every page of the gallery. */
export const PLAYGROUND_ARTIFACTS_QUERY_KEY = "useGetPlaygroundArtifacts";

/**
 * One page of the caller's artifacts, most recently updated first — the server
 * owns that order, so the gallery never re-sorts within a page.
 *
 * Retry policy is the central one (no retry on 4xx, retry 5xx), so no `retry`
 * option here.
 */
export const useGetPlaygroundArtifacts: useQueryFunctionType<
  GetPlaygroundArtifactsParams,
  PlaygroundArtifactList
> = (params, options) => {
  const { query } = UseRequestProcessor();

  const getArtifactsFn = async (): Promise<PlaygroundArtifactList> => {
    const { data } = await api.get<PlaygroundArtifactList>(
      buildQueryStringUrl(getURL("ARTIFACTS"), {
        limit: params?.limit,
        offset: params?.offset,
        search: params?.search,
        kind: params?.kind,
        flow_id: params?.flow_id,
      }),
    );
    return data;
  };

  return query(
    [PLAYGROUND_ARTIFACTS_QUERY_KEY, params],
    getArtifactsFn,
    options,
  );
};
