import type {
  AllNodeType,
  EdgeType,
  FlowGraph,
  FlowGraphChange,
} from "@/types/flow";
import { applyGraphChange } from "../flow-graph-change";

type FieldSpec = { value: unknown; display_name?: string; password?: boolean };

const node = (
  id: string,
  displayName: string,
  fields: Record<string, FieldSpec> = {},
): AllNodeType =>
  ({
    id,
    type: "genericNode",
    position: { x: 0, y: 0 },
    data: {
      id,
      type: "Component",
      node: {
        display_name: displayName,
        description: "",
        documentation: "",
        template: Object.fromEntries(
          Object.entries(fields).map(([name, spec]) => [
            name,
            {
              type: "str",
              required: false,
              list: false,
              show: true,
              readonly: false,
              ...spec,
            },
          ]),
        ),
      },
    },
  }) as unknown as AllNodeType;

const edge = (id: string, source: string, target: string): EdgeType =>
  ({ id, source, target }) as EdgeType;

const graph = (nodes: AllNodeType[], edges: EdgeType[] = []) => ({
  nodes,
  edges,
});

describe("applyGraphChange", () => {
  const VALUE = ["data", "node", "template", "t", "value"];
  const noChange: FlowGraphChange = {
    nodes_added: [],
    nodes_removed: [],
    node_values: {},
    edges_added: [],
    edges_removed: [],
  };
  const tValue = (g: { nodes: AllNodeType[] }, id: string) =>
    g.nodes.find((n) => n.id === id)?.data.node?.template?.t?.value;

  it("sets and unsets values at the paths the change names", () => {
    const g = graph([node("a", "Prompt", { t: { value: "old" } })]);

    const { graph: next } = applyGraphChange(g, {
      ...noChange,
      node_values: {
        a: [
          { op: "set", path: VALUE, value: "new" },
          { op: "set", path: ["data", "_harness_hooks"], value: { h: 1 } },
          { op: "unset", path: ["data", "node", "description"] },
        ],
      },
    });

    expect(tValue(next, "a")).toBe("new");
    expect(next.nodes[0].data).toMatchObject({ _harness_hooks: { h: 1 } });
    expect(next.nodes[0].data.node).not.toHaveProperty("description");
  });

  it("leaves a node that already holds the change as it is", () => {
    const g = graph([node("a", "Prompt", { t: { value: "new" } })]);

    const { graph: next, kept } = applyGraphChange(
      g,
      {
        ...noChange,
        node_values: { a: [{ op: "set", path: VALUE, value: "new" }] },
      },
      () => true,
    );

    expect(next.nodes[0]).toBe(g.nodes[0]);
    expect(kept).toEqual([]);
  });

  it("counts a value as held when the save would see no change in it, as undefined against null", () => {
    const g = graph([node("a", "Prompt", { t: { value: undefined } })]);

    const { graph: next, kept } = applyGraphChange(
      g,
      {
        ...noChange,
        node_values: { a: [{ op: "set", path: VALUE, value: null }] },
      },
      () => true,
    );

    expect(next.nodes[0]).toBe(g.nodes[0]);
    expect(kept).toEqual([]);
  });

  it("keeps and reports a value keepsEdit claims, and applies the rest", () => {
    const g = graph([node("a", "Prompt", { t: { value: "mine" } })]);
    const MARK = ["data", "_harness_hooks"];

    const { graph: next, kept } = applyGraphChange(
      g,
      {
        ...noChange,
        node_values: {
          a: [
            { op: "set", path: VALUE, value: "theirs" },
            { op: "set", path: MARK, value: { h: 1 } },
          ],
        },
      },
      (_, path) => path === VALUE,
    );

    expect(tValue(next, "a")).toBe("mine");
    expect(next.nodes[0].data).toMatchObject({ _harness_hooks: { h: 1 } });
    expect(kept).toEqual([{ nodeId: "a", path: VALUE }]);
  });

  it("appends an added node once, and never over a node of that id", () => {
    const added = node("b", "Tool", { t: { value: "theirs" } });
    const change = { ...noChange, nodes_added: [added] };

    const once = applyGraphChange(graph([node("a", "Agent")]), change).graph;
    const present = applyGraphChange(
      graph([node("a", "Agent"), node("b", "Tool", { t: { value: "mine" } })]),
      change,
    ).graph;

    expect(once.nodes.map((n) => n.id)).toEqual(["a", "b"]);
    expect(applyGraphChange(once, change).graph.nodes).toHaveLength(2);
    expect(tValue(present, "b")).toBe("mine");
  });

  it("removes a node together with its edges", () => {
    const g = graph(
      [node("a", "Agent"), node("b", "Tool")],
      [edge("e1", "b", "a")],
    );

    const { graph: next } = applyGraphChange(g, {
      ...noChange,
      nodes_removed: ["b"],
    });

    expect(next.nodes.map((n) => n.id)).toEqual(["a"]);
    expect(next.edges).toEqual([]);
  });

  it("skips an added edge without both endpoints", () => {
    const { graph: next } = applyGraphChange(graph([node("a", "Agent")]), {
      ...noChange,
      edges_added: [edge("e1", "a", "gone")],
    });

    expect(next.edges).toEqual([]);
  });

  it("replaces a changed edge", () => {
    const g = graph(
      [node("a", "Agent"), node("b", "Tool")],
      [edge("e1", "b", "a")],
    );
    const changed = { ...edge("e1", "b", "a"), animated: true };

    const { graph: next } = applyGraphChange(g, {
      ...noChange,
      edges_added: [changed],
      edges_removed: ["e1"],
    });

    expect(next.edges).toEqual([changed]);
  });

  it("never changes the graph it is given, and keeps untouched nodes as they are", () => {
    const g = graph(
      [node("a", "Agent", { t: { value: "old" } }), node("b", "Tool")],
      [edge("e1", "b", "a")],
    );
    const before = JSON.parse(JSON.stringify(g));

    const { graph: next } = applyGraphChange(g, {
      ...noChange,
      node_values: { a: [{ op: "set", path: VALUE, value: "new" }] },
      edges_added: [{ ...edge("e1", "b", "a"), animated: true }],
      edges_removed: ["e1"],
    });

    expect(g).toEqual(before);
    expect(next.nodes[1]).toBe(g.nodes[1]);
  });

  it("gives the same graph when run a second time", () => {
    const g = graph(
      [
        node("a", "Agent", { t: { value: "old" } }),
        node("b", "Tool"),
        node("c", "Gone"),
      ],
      [edge("e1", "b", "a"), edge("e2", "c", "a"), edge("e3", "a", "b")],
    );
    const change: FlowGraphChange = {
      nodes_added: [node("d", "New")],
      nodes_removed: ["c"],
      node_values: {
        a: [
          { op: "set", path: VALUE, value: "new" },
          { op: "unset", path: ["data", "node", "description"] },
        ],
      },
      edges_added: [
        { ...edge("e1", "b", "a"), animated: true },
        edge("e4", "d", "a"),
      ],
      edges_removed: ["e1", "e2"],
    };

    const once = applyGraphChange(g, change).graph;

    expect(applyGraphChange(once, change).graph).toEqual(once);
  });
});

const FIXTURES: Record<
  string,
  { before: FlowGraph; after: FlowGraph; change: FlowGraphChange }
> = require("./fixtures/flow-rewrites.json");

describe("applyGraphChange on what compose writes", () => {
  it.each(Object.keys(FIXTURES))(
    "turns the flow before a %s save into the flow the save wrote",
    (kind) => {
      const { before, after, change } = FIXTURES[kind];

      expect(applyGraphChange(before, change).graph).toEqual(after);
    },
  );
});
