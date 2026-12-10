import { useCallback, useMemo } from "react";
import { useIsFlowReadOnly } from "@/contexts/permissionsContext";
import useFlowStore from "@/stores/flowStore";
import type { EdgeType } from "@/types/flow";
import {
  checkMappingAgainstSample,
  type FieldMappingSampleStatus,
  formatFieldPath,
  getLatestOutputSample,
} from "@/utils/field-mapping";
import {
  type ResolvedFieldMapping,
  resolveEdgeFieldMapping,
} from "./resolve-field-mapping";

export type FieldMappingDetails = ResolvedFieldMapping & {
  mapping: NonNullable<ResolvedFieldMapping["mapping"]>;
  displayPath: string;
  /** How the mapping fares against the source's latest canvas output. */
  sampleStatus: FieldMappingSampleStatus;
};

/**
 * Names, path, and latest-output check for a mapped edge, for the path chip
 * and the edge label. Subscribes only to the edge's two nodes and the source's
 * build results, so other canvas changes don't re-render it.
 */
export function useFieldMappingDetails(
  edge: EdgeType | undefined,
): FieldMappingDetails | null {
  const sourceNode = useFlowStore(
    useCallback(
      (state) => state.nodes.find((node) => node.id === edge?.source),
      [edge?.source],
    ),
  );
  const targetNode = useFlowStore(
    useCallback(
      (state) => state.nodes.find((node) => node.id === edge?.target),
      [edge?.target],
    ),
  );
  const sourceBuilds = useFlowStore(
    useCallback(
      (state) => (edge ? state.flowPool?.[edge.source] : undefined),
      [edge],
    ),
  );

  return useMemo(() => {
    if (!edge?.data?.fieldMapping) return null;
    const nodes = [sourceNode, targetNode].filter(
      (node): node is NonNullable<typeof node> => node !== undefined,
    );
    const resolved = resolveEdgeFieldMapping(edge, nodes);
    if (!resolved?.mapping) return null;
    const sample = getLatestOutputSample(
      sourceBuilds ? { [resolved.sourceNodeId]: sourceBuilds } : undefined,
      resolved.sourceNodeId,
      resolved.outputName,
    );
    return {
      ...resolved,
      mapping: resolved.mapping,
      displayPath: formatFieldPath(resolved.mapping.path),
      sampleStatus: checkMappingAgainstSample(
        sample,
        resolved.mapping.path,
        resolved.kinds,
      ),
    };
  }, [edge, sourceNode, targetNode, sourceBuilds]);
}

/** True when the canvas can't be edited: a locked flow or a read-only share. */
export function useIsCanvasLocked(): boolean {
  const isFlowLocked = useFlowStore((state) => state.currentFlow?.locked);
  const currentFlowId = useFlowStore((state) => state.currentFlow?.id);
  const isReadOnly = useIsFlowReadOnly(currentFlowId);
  return Boolean(isFlowLocked) || isReadOnly;
}
