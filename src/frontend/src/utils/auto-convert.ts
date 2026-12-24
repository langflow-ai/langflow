import { TYPE_MIGRATIONS } from "@/constants/constants";
import type {
  AllNodeType,
  AutoConvertType,
  ConvertibleType,
  EdgeDataType,
  sourceHandleType,
  targetHandleType,
} from "@/types/flow";

/**
 * Automatic conversion between Message, JSON, and Table on a connection.
 * The engine reads `edge.data.autoConvert`; see
 * src/lfx/src/lfx/graph/edge/auto_convert.py, which these rules must match.
 */

/** When an input takes several other types, the one that keeps the most structure wins. */
const CONVERSION_ORDER: Record<ConvertibleType, ConvertibleType[]> = {
  Message: ["JSON", "Table"],
  JSON: ["Table", "Message"],
  Table: ["JSON", "Message"],
};

const currentName = (type: string): string => TYPE_MIGRATIONS[type] ?? type;

const isConvertible = (type: string): type is ConvertibleType =>
  type in CONVERSION_ORDER;

/** The current name of the first convertible type a source handle emits. */
export function getConvertibleSource(
  sourceHandle: sourceHandleType,
): ConvertibleType | undefined {
  return (sourceHandle.output_types ?? []).map(currentName).find(isConvertible);
}

/** A loop hands its items over, and collects its results, without reading the edge. */
function canEdgeConvert(
  sourceHandle: sourceHandleType,
  targetHandle: targetHandleType,
  sourceNode?: AllNodeType,
): boolean {
  if (targetHandle.output_types) return false;
  if (sourceNode?.type !== "genericNode") return true;
  const node = sourceNode.data.node;
  const templateType: unknown = node?.template?._type;
  // Only current components read their results per edge.
  if (typeof templateType === "string" && templateType !== "Component") {
    return false;
  }
  return !node?.outputs?.find((output) => output.name === sourceHandle.name)
    ?.allows_loop;
}

/**
 * The conversion a connection needs, or undefined when its types already match
 * or can't be converted.
 */
export function resolveAutoConvert(
  sourceHandle: sourceHandleType,
  targetHandle: targetHandleType,
  sourceNode?: AllNodeType,
): AutoConvertType | undefined {
  if (!canEdgeConvert(sourceHandle, targetHandle, sourceNode)) return undefined;
  const accepted = (targetHandle.inputTypes ?? []).map(currentName);
  const emitted = (sourceHandle.output_types ?? []).map(currentName);
  if (
    emitted.some(
      (type) =>
        accepted.includes(type) || type === currentName(targetHandle.type),
    )
  ) {
    return undefined;
  }
  const source = getConvertibleSource(sourceHandle);
  if (!source) return undefined;
  const to = CONVERSION_ORDER[source].find((type) => accepted.includes(type));
  return to && { version: 1, to };
}

export function buildEdgeData(
  sourceHandle: sourceHandleType,
  targetHandle: targetHandleType,
  nodes: AllNodeType[],
): EdgeDataType {
  const autoConvert = resolveAutoConvert(
    sourceHandle,
    targetHandle,
    nodes.find((node) => node.id === sourceHandle.id),
  );
  return {
    targetHandle,
    sourceHandle,
    ...(autoConvert && { autoConvert }),
  };
}

/**
 * Bring a saved conversion up to date after either end of its edge changed.
 * Returns false when the two ends can no longer be connected.
 */
export function refreshAutoConvert(
  data: EdgeDataType,
  sourceNode?: AllNodeType,
): boolean {
  if (!data.autoConvert) return true;
  const { sourceHandle, targetHandle } = data;
  const source = getConvertibleSource(sourceHandle);
  const accepted = (targetHandle.inputTypes ?? []).map(currentName);
  const to = currentName(data.autoConvert.to);
  if (
    source &&
    source !== to &&
    accepted.includes(to) &&
    canEdgeConvert(sourceHandle, targetHandle, sourceNode)
  ) {
    return true;
  }

  const next = resolveAutoConvert(sourceHandle, targetHandle, sourceNode);
  if (next) {
    data.autoConvert = next;
    return true;
  }
  delete data.autoConvert;
  return (sourceHandle.output_types ?? []).some((type) =>
    [...accepted, currentName(targetHandle.type)].includes(currentName(type)),
  );
}
