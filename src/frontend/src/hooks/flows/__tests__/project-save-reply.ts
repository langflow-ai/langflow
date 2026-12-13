import { isEqual } from "lodash";
import type { ProjectSaveResult } from "@/pages/MainPage/entities";
import type {
  FlowGraph,
  FlowGraphChange,
  FlowType,
  FlowValueChange,
  FlowVersionState,
} from "@/types/flow";

const ABSENT = Symbol("absent");

const isDict = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

function* valueChanges(
  before: unknown,
  after: unknown,
  path: string[] = [],
): Generator<FlowValueChange> {
  if (isDict(before) && isDict(after)) {
    const keys = [...new Set([...Object.keys(before), ...Object.keys(after)])];
    for (const key of keys.sort()) {
      yield* valueChanges(
        Object.hasOwn(before, key) ? before[key] : ABSENT,
        Object.hasOwn(after, key) ? after[key] : ABSENT,
        [...path, key],
      );
    }
  } else if (after === ABSENT) {
    yield { op: "unset", path };
  } else if (before === ABSENT || !isEqual(before, after)) {
    yield { op: "set", path, value: after };
  }
}

export const graphChange = (
  before: FlowGraph,
  after: FlowGraph,
): FlowGraphChange => {
  const byId = <T extends { id: string }>(items: T[]) =>
    new Map(items.map((item) => [item.id, item]));
  const oldNodes = byId(before.nodes);
  const newNodes = byId(after.nodes);
  const oldEdges = byId(before.edges.filter(({ id }) => id));
  const newEdges = byId(after.edges.filter(({ id }) => id));
  const nodeValues: Record<string, FlowValueChange[]> = {};
  for (const [id, node] of newNodes) {
    if (!oldNodes.has(id)) continue;
    const ops = [...valueChanges(oldNodes.get(id), node)];
    if (ops.length) nodeValues[id] = ops;
  }
  return {
    nodes_added: [...newNodes.values()].filter(({ id }) => !oldNodes.has(id)),
    nodes_removed: [...oldNodes.keys()].filter((id) => !newNodes.has(id)),
    node_values: nodeValues,
    edges_added: [...newEdges.values()].filter(
      (edge) => !isEqual(oldEdges.get(edge.id), edge),
    ),
    edges_removed: [...oldEdges.entries()]
      .filter(([id, edge]) => !isEqual(newEdges.get(id), edge))
      .map(([id]) => id),
  };
};

const graphOf = (flow: FlowType): FlowGraph => ({
  nodes: flow.data?.nodes ?? [],
  edges: flow.data?.edges ?? [],
});

export const projectSaveReply = (
  flowId: string,
  before: FlowType,
  after: FlowType,
  builtOn: FlowVersionState,
): Pick<ProjectSaveResult, "flows_updated" | "flow_rewrites"> => ({
  flows_updated: 1,
  flow_rewrites: {
    [flowId]: {
      built_on: builtOn,
      version_token: after.version_token as string,
      updated_at: after.updated_at as string,
      change: graphChange(graphOf(before), graphOf(after)),
    },
  },
});
