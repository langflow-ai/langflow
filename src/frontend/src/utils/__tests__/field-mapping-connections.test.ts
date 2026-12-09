import type { AllNodeType, EdgeType } from "@/types/flow";
import {
  cleanEdges,
  connectionNeedsFieldMapping,
  isValidConnection,
  reconnectEdges,
  scapedJSONStringfy,
} from "@/utils/reactflowUtils";
import {
  connectionTo,
  mappedEdge,
  SOURCE_HANDLE,
  SOURCE_ID,
  sourceNode,
  TARGET_ID,
  targetNode,
} from "./field-mapping-fixtures";

const nodes = () => [sourceNode(), targetNode()];

describe("connecting a structured output to an input", () => {
  it("allows a Data output onto a text field, as a field mapping", () => {
    const connection = connectionTo("to_number");

    expect(isValidConnection(connection, nodes(), [])).toBe(true);
    expect(connectionNeedsFieldMapping(connection, nodes())).toBe(true);
  });

  it("allows whole-number and true-or-false fields too", () => {
    for (const field of ["retries", "urgent"] as const) {
      expect(isValidConnection(connectionTo(field), nodes(), [])).toBe(true);
      expect(connectionNeedsFieldMapping(connectionTo(field), nodes())).toBe(
        true,
      );
    }
  });

  it("passes the whole output where the types already match", () => {
    const connection = connectionTo("payload");

    expect(isValidConnection(connection, nodes(), [])).toBe(true);
    expect(connectionNeedsFieldMapping(connection, nodes())).toBe(false);
  });

  it("refuses a secret field", () => {
    const connection = connectionTo("api_key");

    expect(isValidConnection(connection, nodes(), [])).toBe(false);
    expect(connectionNeedsFieldMapping(connection, nodes())).toBe(false);
  });

  it("refuses an output that has no fields to map", () => {
    const messageSource = sourceNode({
      types: ["Message"],
      selected: "Message",
    });
    const connection = {
      ...connectionTo("retries"),
      sourceHandle: scapedJSONStringfy({
        ...SOURCE_HANDLE,
        output_types: ["Message"],
      }),
    };

    expect(
      isValidConnection(connection, [messageSource, targetNode()], []),
    ).toBe(false);
  });

  it("refuses a second edge into a field that takes one", () => {
    const connection = connectionTo("to_number");
    const existing = { ...mappedEdge("to_number"), ...connection };

    expect(isValidConnection(connection, nodes(), [existing])).toBe(false);
  });

  it("does not ask for a field when a handle can't be read", () => {
    expect(
      connectionNeedsFieldMapping(
        { ...connectionTo(), targetHandle: "not a handle" },
        nodes(),
      ),
    ).toBe(false);
    expect(
      connectionNeedsFieldMapping(
        { ...connectionTo(), targetHandle: null },
        nodes(),
      ),
    ).toBe(false);
  });
});

describe("keeping a mapping", () => {
  it("keeps a mapped edge and its mapping when the flow loads", () => {
    const edge = mappedEdge("to_number");

    const result = cleanEdges(nodes(), [edge]) as unknown;
    const kept = (
      Array.isArray(result) ? result : (result as { edges: EdgeType[] }).edges
    ) as EdgeType[];

    expect(kept).toHaveLength(1);
    expect(kept[0].id).toBe(edge.id);
    expect(kept[0].data?.fieldMapping).toEqual(edge.data?.fieldMapping);
  });

  it("keeps the mapping when a group reconnects its edges", () => {
    const inner = targetNode();
    const group = {
      id: "Group-1",
      type: "genericNode",
      position: { x: 0, y: 0 },
      data: {
        id: "Group-1",
        type: "GroupNode",
        node: {
          display_name: "Group",
          template: {},
          flow: { data: { nodes: [inner], edges: [] } },
        },
      },
    } as unknown as AllNodeType;
    const edge = mappedEdge("to_number");

    const [reconnected] = reconnectEdges(group, [edge]);

    expect(reconnected.target).toBe("Group-1");
    expect(reconnected.data?.targetHandle).toMatchObject({
      id: "Group-1",
      fieldName: `to_number_${TARGET_ID}`,
      proxy: { id: TARGET_ID, field: "to_number" },
    });
    expect(reconnected.data?.sourceHandle).toMatchObject({ id: SOURCE_ID });
    expect(reconnected.data?.fieldMapping).toEqual(edge.data?.fieldMapping);
  });

  it("keeps a mapped edge into a field without a handle when the flow loads", () => {
    // `retries` declares no input types and `recipient` declares an empty
    // list; the handle each would show while mapped keeps that difference.
    for (const field of ["retries", "recipient"] as const) {
      const edge = mappedEdge(field);

      const { edges: kept } = cleanEdges(nodes(), [edge]);

      expect(kept).toHaveLength(1);
      expect(kept[0].id).toBe(edge.id);
      expect(kept[0].targetHandle).toBe(edge.targetHandle);
      expect(kept[0].data?.fieldMapping).toEqual(edge.data?.fieldMapping);
    }
  });

  it("does not add a mapping to an edge that had none", () => {
    const edge = mappedEdge("payload", null);
    const result = cleanEdges(nodes(), [edge]) as unknown;
    const kept = (
      Array.isArray(result) ? result : (result as { edges: EdgeType[] }).edges
    ) as EdgeType[];

    expect(kept[0].data).not.toHaveProperty("fieldMapping");
  });
});
