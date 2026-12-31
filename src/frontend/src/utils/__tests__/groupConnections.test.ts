import useFlowStore from "@/stores/flowStore";
import type { EdgeType, GenericNodeType } from "@/types/flow";
import { createFieldMapping, withFieldMapping } from "../field-mapping";
import {
  cleanEdges,
  expandGroupNode,
  getHandleId,
  groupSelection,
  scapedJSONStringfy,
} from "../reactflowUtils";

function component(id: string, type: string): GenericNodeType {
  return {
    id,
    type: "genericNode",
    position: { x: 0, y: 0 },
    data: {
      id,
      type,
      node: {
        display_name: id,
        template: {
          text: {
            name: "text",
            type: "str",
            input_types: ["Message"],
            show: true,
          },
        },
        outputs: [{ name: "message", types: ["Message"], selected: "Message" }],
      },
    },
  } as unknown as GenericNodeType;
}

function connect(from: GenericNodeType, to: GenericNodeType): EdgeType {
  const source = {
    id: from.id,
    name: "message",
    output_types: ["Message"],
    dataType: from.data.type,
  };
  const target = {
    id: to.id,
    fieldName: "text",
    type: "str",
    inputTypes: ["Message"],
  };
  const sourceHandle = scapedJSONStringfy(source);
  const targetHandle = scapedJSONStringfy(target);
  return {
    id: getHandleId(from.id, sourceHandle, to.id, targetHandle),
    source: from.id,
    target: to.id,
    sourceHandle,
    targetHandle,
    data: { sourceHandle: source, targetHandle: target },
  };
}

const input = component("in", "ChatInput");
const a = component("a", "CombineText");
const b = component("b", "CombineText");
const output = component("out", "ChatOutput");
const nodes = [input, a, b, output];
const edges = [connect(input, a), connect(a, b), connect(b, output)];
const selection = { nodes: [a, b], edges: [edges[1]] };

describe("connections across a group", () => {
  const initial = useFlowStore.getState();
  afterEach(() => useFlowStore.setState(initial, true));

  it("preserves both boundary edges across save, reload and ungroup", () => {
    const grouped = groupSelection(selection, nodes, edges, "Group");
    expect(grouped.brokenEdges).toEqual([]);
    const store = useFlowStore.getState();
    store.setNodesAndEdges(grouped.nodes, grouped.edges);
    const saved = JSON.parse(
      JSON.stringify({
        nodes: useFlowStore.getState().nodes,
        edges: useFlowStore.getState().edges,
      }),
    );
    const group = saved.nodes[2] as GenericNodeType;
    const { flow, template, outputs } = group.data.node;
    const [first, last] = flow!.data!.nodes;
    const restored = cleanEdges(saved.nodes, saved.edges);
    expect(restored.brokenEdges).toEqual([]);
    expect(restored.edges.map((e) => [e.source, e.target])).toEqual([
      ["in", group.id],
      [group.id, "out"],
    ]);
    expect(restored.edges[0].data?.targetHandle.proxy).toEqual({
      id: first.id,
      field: "text",
    });
    expect(restored.edges[1].data?.sourceHandle.name).toBe(
      last.id + "_message",
    );
    useFlowStore.setState(saved);
    expandGroupNode(group.id, flow!, template, store.setNodesAndEdges, outputs);
    const state = useFlowStore.getState();
    const [left, right] = state.nodes.slice(-2) as GenericNodeType[];
    expect(state.edges).toHaveLength(3);
    expect(state.edges).toEqual(
      expect.arrayContaining([
        expect.objectContaining(connect(input, left)),
        expect.objectContaining(connect(left, right)),
        expect.objectContaining(connect(right, output)),
      ]),
    );
  });

  it("keeps the field mapping when rewriting boundary handles", () => {
    const mapping = createFieldMapping(["text"]);
    const incoming = withFieldMapping(edges[0], mapping);
    const grouped = groupSelection(
      selection,
      nodes,
      [incoming, edges[1], edges[2]],
      "Group",
    );
    const group = grouped.nodes[2] as GenericNodeType;
    const { flow, template, outputs } = group.data.node;
    expect(grouped.edges[0].data?.fieldMapping).toEqual(mapping);

    const store = useFlowStore.getState();
    store.setNodesAndEdges(grouped.nodes, grouped.edges);
    expandGroupNode(group.id, flow!, template, store.setNodesAndEdges, outputs);
    const restored = useFlowStore
      .getState()
      .edges.find((edge) => edge.source === input.id);
    expect(restored?.data?.fieldMapping).toEqual(mapping);
    expect(restored?.target).not.toBe(group.id);
  });

  it("keeps unrelated edges exactly once", () => {
    const other = component("other", "ChatOutput");
    const outside = connect(input, other);
    const grouped = groupSelection(
      selection,
      [...nodes, other],
      [...edges, outside],
      "Group",
    );
    expect(grouped.edges).toHaveLength(3);
    expect(grouped.edges).toContainEqual(outside);
  });

  it("reports a shared output that the group cannot expose", () => {
    const grouped = groupSelection(
      selection,
      nodes,
      [edges[0], edges[1], connect(a, output)],
      "Group",
    );
    expect(grouped.brokenEdges).toHaveLength(1);
    expect(grouped.brokenEdges[0].target.displayName).toBe("out");
    expect(a.id).toBe("a");
  });

  it.each([false, true])(
    "restores the connected output after changing the group selection (group_outputs: %s)",
    (independent) => {
      const grouped = groupSelection(selection, nodes, edges, "Group");
      const group = grouped.nodes[2] as GenericNodeType;
      const { flow, template, outputs } = group.data.node;
      const child = flow!.data!.nodes[1] as GenericNodeType;
      const first = child.data.node.outputs![0];
      child.data.selected_output = first.name;
      first.group_outputs = independent;
      child.data.node.outputs!.push({
        ...first,
        name: "other",
        selected: independent ? "Message" : undefined,
      });
      const next = {
        ...outputs![0],
        name: child.id + "_other",
        proxy: { ...outputs![0].proxy!, name: "other" },
        group_outputs: independent,
      };
      outputs![0].selected = independent ? "Message" : undefined;
      outputs!.push(next);
      const outgoing = grouped.edges[1];
      outgoing.data!.sourceHandle.name = next.name;
      outgoing.sourceHandle = scapedJSONStringfy(outgoing.data!.sourceHandle);
      useFlowStore.setState({ nodes: grouped.nodes, edges: grouped.edges });
      expandGroupNode(
        group.id,
        flow!,
        template,
        initial.setNodesAndEdges,
        outputs,
      );
      const state = useFlowStore.getState();
      const restored = state.nodes.at(-1) as GenericNodeType;
      expect(
        state.edges.find((e) => e.target === output.id)?.data?.sourceHandle
          .name,
      ).toBe("other");
      expect(restored.data.selected_output).toBe(
        independent ? "message" : "other",
      );
      expect(restored.data.node.outputs!.map((o) => o.selected)).toEqual([
        independent ? "Message" : undefined,
        "Message",
      ]);
    },
  );

  it("keeps a saved group intact if a hidden input invalidates an internal connection", () => {
    const grouped = groupSelection(selection, nodes, edges, "Group");
    const group = grouped.nodes[2] as GenericNodeType;
    const { flow, template, outputs } = group.data.node;
    const child = flow!.data!.nodes[1] as GenericNodeType;
    child.data.node.template.text.show = false;
    useFlowStore.setState({ nodes: grouped.nodes, edges: grouped.edges });
    const commit = jest.fn();
    const rejected = expandGroupNode(
      group.id,
      flow!,
      template,
      commit,
      outputs,
    );
    expect(commit).not.toHaveBeenCalled();
    expect(rejected).toHaveLength(1);
    expect(useFlowStore.getState().nodes).toContain(group);
  });
});
