import type { Connection } from "@xyflow/react";
import type { FieldMappingRequest } from "@/stores/fieldMappingStore";
import type { InputFieldType, OutputFieldType } from "@/types/api";
import type {
  AllNodeType,
  EdgeFieldMapping,
  EdgeType,
  sourceHandleType,
  targetHandleType,
} from "@/types/flow";
import {
  canFallBackToSavedValue,
  canMapConnection,
  type FieldMappingTargetKind,
  getMappableSourceOutput,
  getMappingTargetKinds,
  readFieldMapping,
} from "@/utils/field-mapping";
import {
  connectionNeedsFieldMapping,
  handleTypesMatch,
  scapeJSONParse,
} from "@/utils/reactflowUtils";

/** Both ends of a mapped (or mappable) connection, read from the canvas. */
export type ResolvedFieldMapping = {
  sourceNodeId: string;
  sourceName: string;
  outputName: string;
  outputLabel: string;
  targetName: string;
  fieldName: string;
  fieldLabel: string;
  field: InputFieldType;
  kinds: FieldMappingTargetKind[];
  /** False when the field loads a global variable, which a mapping can't fall back to. */
  canFallBack: boolean;
  /** True when the edge could pass the whole output instead. */
  typesMatch: boolean;
  mapping: Required<EdgeFieldMapping> | null;
};

const nodeName = (node: AllNodeType | undefined, fallback: string): string =>
  (node?.type === "genericNode" && node.data.node?.display_name) || fallback;

const parseHandle = <T>(handle: string | null | undefined): T | undefined => {
  if (!handle) return undefined;
  try {
    return scapeJSONParse(handle) as T;
  } catch {
    return undefined;
  }
};

/**
 * Reads the source output and target field an edge or connection joins, or
 * null when either end can't carry a mapping (for example after a component
 * update removed the field).
 */
export function resolveFieldMappingEnds({
  sourceHandle,
  targetHandle,
  nodes,
  mapping,
}: {
  sourceHandle: sourceHandleType | undefined;
  targetHandle: targetHandleType | undefined;
  nodes: AllNodeType[];
  mapping?: unknown;
}): ResolvedFieldMapping | null {
  if (!sourceHandle || !targetHandle?.fieldName) return null;
  const sourceNode = nodes.find((node) => node.id === sourceHandle.id);
  const output: OutputFieldType | undefined = getMappableSourceOutput(
    sourceNode,
    sourceHandle.name,
  );
  const targetNode = nodes.find((node) => node.id === targetHandle.id);
  if (!output || !targetNode || targetNode.type !== "genericNode") return null;
  const component = targetNode.data.node;
  const field = component?.template?.[targetHandle.fieldName];
  const kinds = getMappingTargetKinds(field, Boolean(component?.tool_mode));
  if (!field || kinds.length === 0) return null;
  return {
    sourceNodeId: sourceHandle.id,
    sourceName: nodeName(sourceNode, sourceHandle.id),
    outputName: output.name,
    outputLabel: output.display_name || output.name,
    targetName: nodeName(targetNode, targetHandle.id),
    fieldName: targetHandle.fieldName,
    fieldLabel: field.display_name || targetHandle.fieldName,
    field,
    kinds,
    canFallBack: canFallBackToSavedValue(field),
    typesMatch: handleTypesMatch(sourceHandle, targetHandle),
    mapping: readFieldMapping(mapping),
  };
}

export function resolveEdgeFieldMapping(
  edge: EdgeType | undefined,
  nodes: AllNodeType[],
): ResolvedFieldMapping | null {
  if (!edge) return null;
  return resolveFieldMappingEnds({
    sourceHandle:
      edge.data?.sourceHandle ??
      parseHandle<sourceHandleType>(edge.sourceHandle),
    targetHandle:
      edge.data?.targetHandle ??
      parseHandle<targetHandleType>(edge.targetHandle),
    nodes,
    mapping: edge.data?.fieldMapping,
  });
}

export function resolveConnectionFieldMapping(
  connection: Connection,
  nodes: AllNodeType[],
): ResolvedFieldMapping | null {
  return resolveFieldMappingEnds({
    sourceHandle: parseHandle<sourceHandleType>(connection.sourceHandle),
    targetHandle: parseHandle<targetHandleType>(connection.targetHandle),
    nodes,
  });
}

export function resolveFieldMappingRequest(
  request: FieldMappingRequest | null,
  nodes: AllNodeType[],
  edges: EdgeType[],
): ResolvedFieldMapping | null {
  if (!request) return null;
  if (request.mode === "create") {
    return resolveConnectionFieldMapping(request.connection, nodes);
  }
  return resolveEdgeFieldMapping(
    edges.find((edge) => edge.id === request.edgeId),
    nodes,
  );
}

/** The mapped edge into one field of a node, if any. */
export const findMappedEdge = (
  edges: EdgeType[],
  nodeId: string,
  fieldName: string,
): EdgeType | undefined =>
  edges.find(
    (edge) =>
      edge.target === nodeId &&
      edge.data?.targetHandle?.fieldName === fieldName &&
      edge.data?.fieldMapping !== undefined,
  );

/**
 * What happens to a mapping when an edge's end is dragged to a new handle.
 * The mapping reads one field of the source output, so it stays only while
 * the source output is the same and the new input can take a mapped value.
 * Without one, a new input that can take only one field needs the picker.
 */
export function fieldMappingAfterReconnect(
  oldEdge: EdgeType,
  connection: Connection,
  nodes: AllNodeType[],
):
  | { needsPicker: true }
  | { needsPicker: false; fieldMapping: EdgeFieldMapping | undefined } {
  const keeps =
    oldEdge.data?.fieldMapping !== undefined &&
    oldEdge.source === connection.source &&
    oldEdge.sourceHandle === connection.sourceHandle &&
    canMapConnection(
      parseHandle<sourceHandleType>(connection.sourceHandle),
      parseHandle<targetHandleType>(connection.targetHandle),
      nodes,
    );
  if (keeps) {
    return { needsPicker: false, fieldMapping: oldEdge.data?.fieldMapping };
  }
  if (connectionNeedsFieldMapping(connection, nodes)) {
    return { needsPicker: true };
  }
  return { needsPicker: false, fieldMapping: undefined };
}
