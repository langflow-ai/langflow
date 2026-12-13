import { cloneDeep, get, has, setWith, unset } from "lodash";
import type { AllNodeType, FlowGraph, FlowGraphChange } from "@/types/flow";
import { sameValue } from "@/utils/stable-stringify";

type KeptValue = { nodeId: string; path: string[] };

const byId = <T extends { id: string }>(items: T[]): Map<string, T> =>
  new Map(items.map((item) => [item.id, item]));

/** A change a server write states, applied to a graph. A value keepsEdit claims stays and is reported. */
export const applyGraphChange = (
  graph: FlowGraph,
  change: FlowGraphChange,
  keepsEdit: (node: AllNodeType, path: string[]) => boolean = () => false,
): { graph: FlowGraph; kept: KeptValue[] } => {
  const removedNodes = new Set(change.nodes_removed);
  const kept: KeptValue[] = [];
  const nodes = graph.nodes
    .filter(({ id }) => !removedNodes.has(id))
    .map((node) => {
      let next: AllNodeType | undefined;
      for (const op of change.node_values[node.id] ?? []) {
        const holds =
          op.op === "set"
            ? has(node, op.path) && sameValue(get(node, op.path), op.value)
            : !has(node, op.path);
        if (holds) continue;
        if (keepsEdit(node, op.path)) {
          kept.push({ nodeId: node.id, path: op.path });
          continue;
        }
        // Cloned only when an op lands, so React Flow's state on every other node stays as it is.
        next ??= cloneDeep(node);
        if (op.op === "set")
          setWith(next, op.path, cloneDeep(op.value), Object);
        else unset(next, op.path);
      }
      return next ?? node;
    });
  const nodeIds = new Set(nodes.map(({ id }) => id));
  for (const node of change.nodes_added) {
    if (nodeIds.has(node.id)) continue;
    nodes.push(cloneDeep(node));
    nodeIds.add(node.id);
  }
  const added = byId(change.edges_added);
  const removedEdges = new Set(change.edges_removed);
  const edges = graph.edges.filter((edge) => {
    if (!removedEdges.has(edge.id)) return true;
    const replacement = added.get(edge.id);
    return replacement !== undefined && sameValue(edge, replacement);
  });
  const edgeIds = new Set(edges.map(({ id }) => id));
  for (const edge of change.edges_added) {
    if (!edgeIds.has(edge.id)) edges.push(cloneDeep(edge));
  }
  return {
    graph: {
      nodes,
      edges: edges.filter(
        ({ source, target }) => nodeIds.has(source) && nodeIds.has(target),
      ),
    },
    kept,
  };
};
