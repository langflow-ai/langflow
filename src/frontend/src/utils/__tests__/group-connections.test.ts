import { cloneDeep } from "lodash";
import useFlowStore from "@/stores/flowStore";
import type { APIClassType, OutputFieldType } from "@/types/api";
import type { EdgeType, GenericNodeType, targetHandleType } from "@/types/flow";
import {
  cleanEdges,
  expandGroupNode,
  getHandleId,
  groupSelection,
  scapedJSONStringfy,
} from "../reactflowUtils";

const output = (
  name: string,
  extra: Partial<OutputFieldType> = {},
): OutputFieldType => ({
  name,
  display_name: name,
  types: ["Message"],
  selected: "Message",
  ...extra,
});

function component(id: string, outputs = [output("message")]): GenericNodeType {
  const node = {
    display_name: id,
    description: "",
    documentation: "",
    template: {
      text: {
        name: "text",
        display_name: "Text",
        type: "str",
        input_types: ["Message"],
        required: false,
        list: false,
        show: true,
        readonly: false,
        advanced: false,
        value: "",
      },
    },
    outputs,
  } as unknown as APIClassType;
  return {
    id,
    type: "genericNode",
    position: { x: 0, y: 0 },
    data: { id, type: "Text", node },
  };
}

function connect(
  source: GenericNodeType,
  target: GenericNodeType,
  { name = "message", handle = {} as Partial<targetHandleType> } = {},
): EdgeType {
  const sourceHandle = {
    dataType: source.data.type,
    id: source.id,
    name,
    output_types: ["Message"],
  };
  const targetHandle = {
    fieldName: "text",
    id: target.id,
    inputTypes: ["Message"],
    type: "str",
    ...handle,
  };
  const from = scapedJSONStringfy(sourceHandle);
  const to = scapedJSONStringfy(targetHandle);
  return {
    id: getHandleId(source.id, from, target.id, to),
    source: source.id,
    target: target.id,
    sourceHandle: from,
    targetHandle: to,
    data: { sourceHandle, targetHandle },
  };
}

const first = component("first");
const a = component("a");
const b = component("b");
const last = component("last");
const chain = [connect(first, a), connect(a, b), connect(b, last)];

function group(
  selected: GenericNodeType[],
  nodes: GenericNodeType[],
  edges: EdgeType[],
) {
  const grouped = groupSelection(
    { nodes: selected, edges: [] },
    nodes,
    edges,
    "Group",
  );
  return { ...grouped, node: grouped.nodes.at(-1) as GenericNodeType };
}

/** Ungroups through the real store and returns what the canvas then holds. */
function ungroup(nodes: GenericNodeType[], edges: EdgeType[], groupId: string) {
  const store = useFlowStore.getState();
  useFlowStore.setState(cloneDeep({ nodes, edges }));
  const { node } = useFlowStore.getState().nodes.find((n) => n.id === groupId)!
    .data as GenericNodeType["data"];
  expandGroupNode(
    groupId,
    node.flow!,
    node.template,
    store.setNodesAndEdges,
    node.outputs,
  );
  const state = useFlowStore.getState();
  return {
    nodes: state.nodes as GenericNodeType[],
    edges: state.edges,
    find: (name: string) =>
      state.nodes.find(
        (n) => n.data.node?.display_name === name,
      ) as GenericNodeType,
  };
}

const ends = (edges: EdgeType[]) => edges.map((e) => [e.source, e.target]);

describe("connections across a group's boundary", () => {
  const initial = useFlowStore.getState();
  afterEach(() => useFlowStore.setState(initial, true));

  it("should attach boundary connections to the group when components are grouped", () => {
    const other = component("other");
    const unrelated = connect(first, other);

    const { nodes, edges, node, brokenEdges } = group(
      [a, b],
      [first, a, b, last, other],
      [...chain, unrelated],
    );

    expect(brokenEdges).toEqual([]);
    expect(edges[0]).toBe(unrelated);
    expect(ends(edges.slice(1))).toEqual([
      ["first", node.id],
      [node.id, "last"],
    ]);
    const [innerA, innerB] = node.data.node.flow!.data!.nodes;
    expect(edges[1].data!.targetHandle).toMatchObject({
      fieldName: `text_${innerA.id}`,
      proxy: { id: innerA.id, field: "text" },
    });
    expect(edges[2].data!.sourceHandle).toMatchObject({
      name: `${innerB.id}_message`,
      dataType: "GroupNode",
    });
    // Loading the saved flow validates every handle and must change none.
    const saved = JSON.parse(JSON.stringify({ nodes, edges }));
    const loaded = cleanEdges(saved.nodes, saved.edges);
    expect(loaded.brokenEdges).toEqual([]);
    expect(loaded.edges.map((e) => e.id)).toEqual(edges.map((e) => e.id));
  });

  it("should show the connected output when the group exposes several", () => {
    const model = component("model", [
      output("message"),
      output("model", { selected: undefined }),
    ]);
    const end = component("end", [output("message", { selected: undefined })]);

    const { nodes, edges, node } = group(
      [model, end],
      [model, end, last],
      [connect(model, end), connect(end, last)],
    );

    expect(node.data.node.outputs).toHaveLength(2);
    expect(node.data.selected_output).toBe(edges[0].data!.sourceHandle.name);
    expect(cleanEdges(nodes, edges).edges).toHaveLength(1);
  });

  it("should keep one output and report the others when the group shows one output", () => {
    const x = component("x");
    const y = component("y");

    const { nodes, edges, brokenEdges, node } = group(
      [x, y],
      [first, x, y, a, last],
      [connect(x, last), connect(x, a), connect(y, first)],
    );

    expect(ends(edges)).toEqual([
      [node.id, "last"],
      [node.id, "a"],
    ]);
    expect(edges[0].data!.sourceHandle.name).toBe(node.data.selected_output);
    expect(cleanEdges(nodes, edges).edges).toHaveLength(2);
    expect(brokenEdges).toEqual([
      {
        source: { nodeDisplayName: "y", outputDisplayName: "message" },
        target: { displayName: "first", field: expect.any(String) },
      },
    ]);
  });

  it("should keep every connection when the group shows all its outputs", () => {
    const router = component("router", [
      output("yes", { group_outputs: true }),
      output("no", { group_outputs: true }),
    ]);

    const { nodes, edges, brokenEdges } = group(
      [router, a],
      [first, router, a, last],
      [
        connect(router, last, { name: "yes" }),
        connect(router, first, { name: "no" }),
      ],
    );

    expect(brokenEdges).toEqual([]);
    expect(edges).toHaveLength(2);
    expect(cleanEdges(nodes, edges).edges).toHaveLength(2);
  });

  it("should never show the canvas without the group's connections while ungrouping", () => {
    const { nodes, edges, node } = group([a, b], [first, a, b, last], chain);
    const edgeCounts: number[] = [];
    const unsubscribe = useFlowStore.subscribe((state) => {
      if (!state.nodes.some((n) => n.id === node.id)) {
        edgeCounts.push(state.edges.length);
      }
    });

    ungroup(nodes as GenericNodeType[], edges, node.id);
    unsubscribe();

    expect(edgeCounts.length).toBeGreaterThan(0);
    expect([...new Set(edgeCounts)]).toEqual([3]);
  });

  it.each([
    ["an output also feeds a grouped component", connect(a, last), "a", "last"],
    [
      "a grouped component fills the same input",
      connect(first, b),
      "first",
      "b",
    ],
    [
      "the target is a loop output",
      connect(last, a, {
        handle: { fieldName: undefined, name: "message" },
      }),
      "last",
      "a",
    ],
  ])("should report the original connection when %s", (_, extra, from, to) => {
    const { edges, brokenEdges } = group(
      [a, b],
      [first, a, b, last],
      [...chain, extra],
    );

    expect(edges).toHaveLength(2);
    expect(brokenEdges).toEqual([
      {
        source: { nodeDisplayName: from, outputDisplayName: "message" },
        target: { displayName: to, field: expect.any(String) },
      },
    ]);
  });

  it("should restore every connection when the group is ungrouped", () => {
    const grouped = group([a, b], [first, a, b, last], chain);

    const { edges, nodes, find } = ungroup(
      grouped.nodes as GenericNodeType[],
      grouped.edges,
      grouped.node.id,
    );

    expect(nodes).toHaveLength(4);
    const [newA, newB] = [find("a"), find("b")];
    expect(edges.map((e) => e.id).sort()).toEqual(
      [connect(first, newA), connect(newA, newB), connect(newB, last)]
        .map((e) => e.id)
        .sort(),
    );
    expect(cleanEdges(nodes, edges).brokenEdges).toEqual([]);
  });

  it("should select the output chosen on the group when it is ungrouped", () => {
    const end = component("end", [
      output("message"),
      output("other", { selected: undefined }),
    ]);
    end.data.selected_output = "message";
    const grouped = group([a, end], [a, end], [connect(a, end)]);
    const [message, other] = grouped.node.data.node.outputs!;
    message.selected = undefined;
    other.selected = "Message";

    const { edges, nodes, find } = ungroup(
      [...(grouped.nodes as GenericNodeType[]), last],
      [connect(grouped.node, last, { name: other.name })],
      grouped.node.id,
    );

    expect(find("end").data.selected_output).toBe("other");
    expect(cleanEdges(nodes, edges).edges).toHaveLength(2);
  });

  it("should keep connections when a group is grouped and ungrouped", () => {
    const c = component("c");
    const inner = group(
      [a, b],
      [first, a, b, c, last],
      [connect(first, a), connect(a, b), connect(b, c), connect(c, last)],
    );
    const outer = group(
      [inner.node, c],
      inner.nodes as GenericNodeType[],
      inner.edges,
    );

    expect(outer.brokenEdges).toEqual([]);
    expect(ends(cleanEdges(outer.nodes, outer.edges).edges).sort()).toEqual(
      [
        ["first", outer.node.id],
        [outer.node.id, "last"],
      ].sort(),
    );

    const { edges, nodes, find } = ungroup(
      outer.nodes as GenericNodeType[],
      outer.edges,
      outer.node.id,
    );

    expect(cleanEdges(nodes, edges).brokenEdges).toEqual([]);
    expect(ends(edges)).toEqual(
      expect.arrayContaining([
        ["first", find("Group").id],
        [find("Group").id, find("c").id],
        [find("c").id, "last"],
      ]),
    );
  });
});
