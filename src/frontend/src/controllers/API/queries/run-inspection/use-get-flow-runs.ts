import type { InfiniteData } from "@tanstack/react-query";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";
import type { FlowRunsQueryParams, RunListResponse, RunSummary } from "./types";

export const FLOW_RUNS_QUERY_KEY = "useGetFlowRunsQuery";
const DEFAULT_PAGE_SIZE = 20;

/** Where the next page starts: after this run, in start time then run ID order. */
interface RunsCursor {
  before: string;
  beforeRunId: string;
}

/**
 * Recorded runs of a flow, newest first, a page at a time. The server pages
 * on start time and run ID, so runs that started at the same moment are never
 * skipped at a page boundary.
 */
export function useGetFlowRunsQuery({
  flowId,
  limit = DEFAULT_PAGE_SIZE,
  enabled = true,
}: FlowRunsQueryParams) {
  const { infiniteQuery } = UseRequestProcessor();

  const result = infiniteQuery<
    RunListResponse,
    InfiniteData<RunListResponse, RunsCursor | null>,
    RunsCursor | null
  >({
    queryKey: [FLOW_RUNS_QUERY_KEY, flowId, limit],
    initialPageParam: null,
    queryFn: async ({ pageParam }) => {
      const { data } = await api.get<RunListResponse>(getURL("RUNS"), {
        params: {
          flow_id: flowId,
          limit,
          ...(pageParam
            ? { before: pageParam.before, before_run_id: pageParam.beforeRunId }
            : {}),
        },
      });
      return data;
    },
    getNextPageParam: (page) =>
      page.next_before && page.next_before_run_id
        ? { before: page.next_before, beforeRunId: page.next_before_run_id }
        : undefined,
    enabled: enabled && !!flowId,
    refetchOnWindowFocus: false,
  });

  const runs: RunSummary[] =
    result.data?.pages.flatMap((page) => page.runs) ?? [];

  return { ...result, runs };
}
