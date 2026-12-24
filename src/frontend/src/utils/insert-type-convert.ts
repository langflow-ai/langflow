import { cloneDeep } from "lodash";
import type { APIClassType } from "@/types/api";
import type { AllNodeType, ConvertibleType, EdgeType } from "@/types/flow";
import {
  getHandleId,
  getNodeId,
  scapedJSONStringfy,
} from "@/utils/reactflowUtils";

export const TYPE_CONVERT_COMPONENT = "TypeConverterComponent";

const OUTPUT_NAMES: Record<ConvertibleType, string> = {
  Message: "message_output",
  JSON: "data_output",
  Table: "dataframe_output",
};

/** Width of a minimized node (`w-48`), and the space to keep on each side of it. */
const MINIMIZED_WIDTH = 192;
const GAP = 80;

/**
 * Replace a converting edge with a Type Convert component wired inline.
 * Returns null when the edge or the component can't be used.
 */
export function insertTypeConvert(
  edgeId: string,
  nodes: AllNodeType[],
  edges: EdgeType[],
  template: APIClassType | undefined,
): { nodes: AllNodeType[]; edges: EdgeType[] } | null {
  const edge = edges.find((e) => e.id === edgeId);
  const to = edge?.data?.autoConvert?.to;
  const source = nodes.find((node) => node.id === edge?.source);
  const target = nodes.find((node) => node.id === edge?.target);
  if (!edge?.data || !to || !source || !target || !template) return null;

  const node = cloneDeep(template);
  const output = node.outputs?.find((o) => o.name === OUTPUT_NAMES[to]);
  const input = node.template.input_data;
  if (!output || !input || !node.template.output_type) return null;
  // The component shows only the output its type selects.
  node.template.output_type.value = to;
  node.outputs = [{ ...output, selected: to }];

  const id = getNodeId(TYPE_CONVERT_COMPONENT);
  const sourceRight = source.position.x + (source.measured?.width ?? 0);
  // Make room by moving the target, and everything at or past it, to the right.
  // A target behind the source is left where it is.
  const space = target.position.x - sourceRight;
  const shift = space > 0 ? Math.max(0, MINIMIZED_WIDTH + 2 * GAP - space) : 0;
  const centerX = (sourceRight + target.position.x + shift) / 2;

  const converter: AllNodeType = {
    id,
    type: "genericNode",
    position: {
      x: centerX - MINIMIZED_WIDTH / 2,
      y: (source.position.y + target.position.y) / 2,
    },
    data: {
      id,
      type: TYPE_CONVERT_COMPONENT,
      node,
      showNode: false,
      selected_output: output.name,
    },
  };

  const connect = (
    from: string,
    to_: string,
    data: NonNullable<EdgeType["data"]>,
  ): EdgeType => {
    const sourceHandle = scapedJSONStringfy(data.sourceHandle);
    const targetHandle = scapedJSONStringfy(data.targetHandle);
    return {
      id: getHandleId(from, sourceHandle, to_, targetHandle),
      source: from,
      target: to_,
      sourceHandle,
      targetHandle,
      data,
    };
  };

  return {
    nodes: [
      ...nodes.map((n) =>
        shift > 0 && n.id !== source.id && n.position.x >= target.position.x
          ? { ...n, position: { ...n.position, x: n.position.x + shift } }
          : n,
      ),
      converter,
    ],
    // Both edges take the replaced one's place, so a list input keeps its order.
    edges: edges.flatMap((e) =>
      e.id === edgeId
        ? [
            connect(edge.source, id, {
              sourceHandle: edge.data!.sourceHandle,
              targetHandle: {
                type: input.type,
                fieldName: "input_data",
                id,
                inputTypes: input.input_types,
              },
            }),
            connect(id, edge.target, {
              sourceHandle: {
                dataType: TYPE_CONVERT_COMPONENT,
                id,
                name: output.name,
                output_types: [to],
              },
              targetHandle: edge.data!.targetHandle,
            }),
          ]
        : [e],
    ),
  };
}
