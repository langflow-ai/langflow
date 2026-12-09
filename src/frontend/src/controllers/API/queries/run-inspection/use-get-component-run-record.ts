import type { useQueryFunctionType } from "../../../../types/api";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";
import type {
  ComponentRunRecord,
  ComponentRunRecordQueryParams,
} from "./types";

export const COMPONENT_RUN_RECORD_QUERY_KEY = "useGetComponentRunRecordQuery";

/**
 * What one component received and returned in one run, one build at a time.
 *
 * The server answers `run_not_found` until the run's record is written, which
 * happens when the run ends. Callers that just watched a run finish pass a
 * `refetchInterval` to poll for a short window.
 */
export const useGetComponentRunRecordQuery: useQueryFunctionType<
  ComponentRunRecordQueryParams,
  ComponentRunRecord
> = ({ flowId, runId, componentId, execution }, options) => {
  const { query } = UseRequestProcessor();

  const getRecordFn = async (): Promise<ComponentRunRecord> => {
    const { data } = await api.get<ComponentRunRecord>(
      `${getURL("RUNS")}/${encodeURIComponent(runId!)}/components/${encodeURIComponent(componentId!)}`,
      { params: { flow_id: flowId, execution } },
    );
    return data;
  };

  return query(
    [COMPONENT_RUN_RECORD_QUERY_KEY, flowId, runId, componentId, execution],
    getRecordFn,
    {
      refetchOnWindowFocus: false,
      ...options,
      enabled:
        !!flowId && !!runId && !!componentId && options?.enabled !== false,
    },
  );
};
