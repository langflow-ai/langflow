import { agentTouchedNodeIds } from "../agent-touched-nodes";

const node = (
  id: string,
  values: Record<string, unknown> = {},
  position = { x: 0, y: 0 },
) => ({
  id,
  position,
  data: {
    node: {
      template: Object.fromEntries(
        Object.entries(values).map(([name, value]) => [
          name,
          { type: "str", value },
        ]),
      ),
    },
  },
});

const edge = (id: string, source: string, target: string) => ({
  id,
  source,
  target,
});

describe("agentTouchedNodeIds", () => {
  it("marks a component the agent added", () => {
    const before = { nodes: [node("a")], edges: [] };
    const after = { nodes: [node("a"), node("b")], edges: [] };

    expect(agentTouchedNodeIds(before, after)).toEqual(["b"]);
  });

  it("marks a component whose field the agent changed", () => {
    const before = { nodes: [node("a", { text: "hi" }), node("b")], edges: [] };
    const after = {
      nodes: [node("a", { text: "hello" }), node("b")],
      edges: [],
    };

    expect(agentTouchedNodeIds(before, after)).toEqual(["a"]);
  });

  it("marks both ends of a connection the agent added", () => {
    const nodes = [node("a"), node("b"), node("c")];
    const before = { nodes, edges: [edge("e1", "a", "b")] };
    const after = {
      nodes,
      edges: [edge("e1", "a", "b"), edge("e2", "b", "c")],
    };

    expect(agentTouchedNodeIds(before, after).sort()).toEqual(["b", "c"]);
  });

  it("leaves a component alone when only its position changed", () => {
    const before = { nodes: [node("a", { text: "hi" })], edges: [] };
    const after = {
      nodes: [node("a", { text: "hi" }, { x: 300, y: 120 })],
      edges: [],
    };

    expect(agentTouchedNodeIds(before, after)).toEqual([]);
  });

  it("does not mark a component the agent removed", () => {
    const before = { nodes: [node("a"), node("b")], edges: [] };
    const after = { nodes: [node("a")], edges: [] };

    expect(agentTouchedNodeIds(before, after)).toEqual([]);
  });

  it("marks each component once", () => {
    const before = { nodes: [node("a")], edges: [] };
    const after = {
      nodes: [node("a"), node("b")],
      edges: [edge("e1", "a", "b")],
    };

    expect(agentTouchedNodeIds(before, after).sort()).toEqual(["a", "b"]);
  });
});
