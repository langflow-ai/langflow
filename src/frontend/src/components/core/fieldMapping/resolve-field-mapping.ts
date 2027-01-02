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
  isValidConnection,
  scapedJSONStringfy,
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

/**
 * Both ends of a `create` or `edit` request. A `field` request has no source
 * until one is chosen, so it resolves through `resolveFieldMappingTarget` and
 * `listFieldMappingSources` instead.
 */
export function resolveFieldMappingRequest(
  request: FieldMappingRequest | null,
  nodes: AllNodeType[],
  edges: EdgeType[],
): ResolvedFieldMapping | null {
  if (!request) return null;
  if (request.mode === "create") {
    return resolveConnectionFieldMapping(request.connection, nodes);
  }
  if (request.mode === "field") return null;
  return resolveEdgeFieldMapping(
    edges.find((edge) => edge.id === request.edgeId),
    nodes,
  );
}

/**
 * The handle of a node's input field, built the way the node renders it and
 * the way `cleanEdges` expects it when the flow loads, so an edge into it
 * keeps its id.
 */
export function getFieldTargetHandle(
  node: AllNodeType | undefined,
  fieldName: string,
): targetHandleType | undefined {
  if (!node || node.type !== "genericNode") return undefined;
  const field = node.data.node?.template?.[fieldName];
  if (!field) return undefined;
  return {
    inputTypes: field.input_types,
    type: field.type,
    id: node.data.id,
    fieldName,
    ...(field.proxy && { proxy: field.proxy }),
  };
}

/**
 * The outputs that show a handle on a node, as `NodeOutputs` renders them: a
 * component whose outputs share one handle shows only the selected output.
 */
export function getOutputsWithHandles(node: AllNodeType): OutputFieldType[] {
  if (node.type !== "genericNode") return [];
  const shown = (node.data.node?.outputs ?? []).filter(
    (output) => !output.hidden,
  );
  const showsEveryOutput =
    shown.some((output) => output.allows_loop || output.group_outputs) ||
    node.data.type === "ConditionalRouter";
  if (showsEveryOutput) return shown;
  const selected =
    shown.find((output) => output.name === node.data.selected_output) ??
    shown[0];
  return selected ? [selected] : [];
}

/** The output handle of a node, as `NodeOutputParameter` builds it. */
const getOutputSourceHandle = (
  node: AllNodeType,
  output: OutputFieldType,
): sourceHandleType => ({
  output_types: [output.selected ?? output.types[0]],
  id: node.data.id,
  dataType: node.data.type,
  name: output.name,
});

/** One output that can pass a field to a field without a handle. */
export type FieldMappingSource = {
  /** Unique among the choices: the source node and output. */
  key: string;
  connection: Connection;
  sourceName: string;
  outputLabel: string;
};

/** The input field a `field` request maps into, or null when it can't take a mapped value. */
export function resolveFieldMappingTarget(
  nodes: AllNodeType[],
  nodeId: string,
  fieldName: string,
): { targetName: string; fieldLabel: string } | null {
  const node = nodes.find((candidate) => candidate.id === nodeId);
  if (!node || node.type !== "genericNode") return null;
  const component = node.data.node;
  const field = component?.template?.[fieldName];
  if (
    !field ||
    getMappingTargetKinds(field, Boolean(component?.tool_mode)).length === 0
  ) {
    return null;
  }
  return {
    targetName: nodeName(node, nodeId),
    fieldLabel: field.display_name || fieldName,
  };
}

/**
 * The outputs on the canvas that can pass one field into this input: JSON or
 * Table outputs that show a handle, on components that don't depend on the
 * target, while the field has no other edge. Each comes with the connection
 * to add, in canvas order.
 */
export function listFieldMappingSources(
  nodes: AllNodeType[],
  edges: EdgeType[],
  targetNodeId: string,
  fieldName: string,
): FieldMappingSource[] {
  const targetHandle = getFieldTargetHandle(
    nodes.find((node) => node.id === targetNodeId),
    fieldName,
  );
  if (!targetHandle) return [];
  const targetHandleId = scapedJSONStringfy(targetHandle);
  const sources: FieldMappingSource[] = [];
  for (const node of nodes) {
    if (node.id === targetNodeId) continue;
    for (const output of getOutputsWithHandles(node)) {
      if (!getMappableSourceOutput(node, output.name)) continue;
      const sourceHandle = getOutputSourceHandle(node, output);
      const connection: Connection = {
        source: node.id,
        sourceHandle: scapedJSONStringfy(sourceHandle),
        target: targetNodeId,
        targetHandle: targetHandleId,
      };
      if (
        !canMapConnection(sourceHandle, targetHandle, nodes) ||
        // Refuses a cycle and a second edge into the field.
        !isValidConnection(connection, nodes, edges)
      ) {
        continue;
      }
      sources.push({
        key: `${node.id}:${output.name}`,
        connection,
        sourceName: nodeName(node, node.id),
        outputLabel: output.display_name || output.name,
      });
    }
  }
  return sources;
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
