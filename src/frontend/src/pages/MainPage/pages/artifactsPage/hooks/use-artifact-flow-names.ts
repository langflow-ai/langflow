import { useMemo } from "react";
import { useGetRefreshFlowsQuery } from "@/controllers/API/queries/flows/use-get-refresh-flows-query";
import type { FlowType } from "@/types/flow";

export interface ArtifactFlowNames {
  flowNames: ReadonlyMap<string, string>;
  isLoading: boolean;
}

/**
 * Flow id → name for the gallery's Flow column. `ArtifactInfo` carries only
 * `flow_id`, and the join is cheap enough to do here rather than widen the
 * artifacts route.
 *
 * If the flow list itself fails to load, the query's own error toast says so
 * and the map stays empty, so those rows read as "Flow unavailable" like a
 * dangling id does — hence the deliberately non-committal tooltip, which says
 * the flow may be deleted rather than asserting it.
 *
 * The header-flow shape is requested (ids and names, no graph data), the same
 * request the app header already makes, so the two share a cache entry. The
 * gallery is reachable by direct URL, where nothing else has loaded the flow
 * list yet, so it cannot rely on `flowsManagerStore` already holding one.
 */
export const useArtifactFlowNames = (): ArtifactFlowNames => {
  const { data, isLoading } = useGetRefreshFlowsQuery({
    get_all: true,
    header_flows: true,
  });

  const flowNames = useMemo(() => {
    const flows: FlowType[] = Array.isArray(data) ? data : [];
    return new Map(flows.map((flow) => [flow.id, flow.name]));
  }, [data]);

  return { flowNames, isLoading };
};
