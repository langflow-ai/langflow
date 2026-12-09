import type { AllNodeType, EdgeType } from "@/types/flow";
import {
  connectionTo,
  mappedEdge,
  SOURCE_HANDLE,
  SOURCE_ID,
  sourceNode,
  TARGET_ID,
  targetNode,
} from "@/utils/__tests__/field-mapping-fixtures";
import { cleanEdges, scapedJSONStringfy } from "@/utils/reactflowUtils";
import {
  fieldMappingAfterReconnect,
  findMappedEdge,
  getFieldTargetHandle,
  getOutputsWithHandles,
  listFieldMappingSources,
  resolveConnectionFieldMapping,
  resolveEdgeFieldMapping,
  resolveFieldMappingRequest,
  resolveFieldMappingTarget,
} from "../resolve-field-mapping";

const nodes = [sourceNode(), targetNode()];

describe("resolving both ends", () => {
  it("names the output and the input of a mapped edge", () => {
    expect(resolveEdgeFieldMapping(mappedEdge("to_number"), nodes)).toEqual(
      expect.objectContaining({
        sourceNodeId: SOURCE_ID,
        sourceName: "Webhook",
        outputName: "output_data",
        outputLabel: "Data",
        targetName: "Send SMS",
        fieldName: "to_number",
        fieldLabel: "To number",
        kinds: ["text"],
        canFallBack: true,
        typesMatch: false,
        mapping: {
          version: 1,
          path: ["payload", "data", "from"],
          onMissing: "error",
        },
      }),
    );
  });

  it("knows when the edge could pass the whole output", () => {
    expect(resolveEdgeFieldMapping(mappedEdge("payload"), nodes)).toEqual(
      expect.objectContaining({ kinds: ["json"], typesMatch: true }),
    );
  });

  it("can't fall back to a field that loads a global variable", () => {
    expect(
      resolveConnectionFieldMapping(connectionTo("sender"), nodes),
    ).toEqual(expect.objectContaining({ canFallBack: false, mapping: null }));
  });

  it("resolves nothing for an input that can't take a mapped value", () => {
    expect(resolveConnectionFieldMapping(connectionTo("api_key"), nodes)).toBe(
      null,
    );
    expect(resolveEdgeFieldMapping(mappedEdge(), [targetNode()])).toBeNull();
    expect(resolveEdgeFieldMapping(undefined, nodes)).toBeNull();
  });

  it("finds the mapped edge into a field", () => {
    const edges = [mappedEdge("payload", null, "plain"), mappedEdge()];

    expect(findMappedEdge(edges, TARGET_ID, "to_number")?.id).toBe("edge-1");
    expect(findMappedEdge(edges, TARGET_ID, "payload")).toBeUndefined();
  });
});

describe("moving an edge's end", () => {
  it("keeps the mapping while the source output stays the same", () => {
    const edge = mappedEdge("to_number");

    expect(
      fieldMappingAfterReconnect(edge, connectionTo("retries"), nodes),
    ).toEqual({ needsPicker: false, fieldMapping: edge.data?.fieldMapping });
  });

  it("drops the mapping where the new input can't take one", () => {
    const edge = mappedEdge("to_number");
    const toLoop = {
      ...connectionTo("to_number"),
      targetHandle: scapedJSONStringfy({
        id: TARGET_ID,
        name: "item",
        output_types: ["Data"],
        dataType: "Loop",
      } as never),
    };

    expect(fieldMappingAfterReconnect(edge, toLoop, nodes)).toEqual({
      needsPicker: false,
      fieldMapping: undefined,
    });
  });

  it("asks for a field again when the source output changes", () => {
    const edge = {
      ...mappedEdge("to_number"),
      source: "Other-1",
      sourceHandle: "other",
    };

    expect(
      fieldMappingAfterReconnect(edge, connectionTo("to_number"), nodes),
    ).toEqual({ needsPicker: true });
  });

  it("asks for a field when a whole-output edge moves to an input that needs one", () => {
    expect(
      fieldMappingAfterReconnect(
        mappedEdge("payload", null),
        connectionTo("to_number"),
        nodes,
      ),
    ).toEqual({ needsPicker: true });
  });

  it("passes the whole output where the types match", () => {
    expect(
      fieldMappingAfterReconnect(
        { ...mappedEdge("to_number"), source: "Other-1" },
        connectionTo("payload"),
        nodes,
      ),
    ).toEqual({ needsPicker: false, fieldMapping: undefined });
  });
});

/** A component on the canvas with the given outputs, by name and types. */
const componentNode = (
  id: string,
  outputs: Record<string, unknown>[],
  data: Record<string, unknown> = {},
): AllNodeType =>
  ({
    id,
    type: "genericNode",
    position: { x: 0, y: 0 },
    data: {
      id,
      type: "Component",
      node: {
        display_name: id,
        template: { _type: "Component" },
        outputs: outputs.map((output) => ({
          display_name: output.name,
          selected: (output.types as string[])[0],
          ...output,
        })),
      },
      ...data,
    },
  }) as unknown as AllNodeType;

describe("mapping into a field without a handle", () => {
  it("builds the field's handle the way the flow keeps it on load", () => {
    const handle = getFieldTargetHandle(targetNode(), "retries");
    expect(handle).toEqual({
      inputTypes: undefined,
      type: "int",
      id: TARGET_ID,
      fieldName: "retries",
    });

    const edge = {
      ...mappedEdge("retries"),
      targetHandle: scapedJSONStringfy(handle!),
    };
    const { edges } = cleanEdges(nodes, [edge]);
    expect(edges.map(({ id }) => id)).toEqual([edge.id]);
    expect(edges[0].targetHandle).toBe(edge.targetHandle);
  });

  it("keeps a group's proxy in the field's handle", () => {
    const group = targetNode();
    const template = group.data.node!.template as Record<string, unknown>;
    template.to_number = {
      ...(template.to_number as object),
      proxy: { id: "Inner-1", field: "to_number" },
    };

    expect(getFieldTargetHandle(group, "to_number")).toMatchObject({
      proxy: { id: "Inner-1", field: "to_number" },
    });
    expect(getFieldTargetHandle(group, "missing")).toBeUndefined();
  });

  it("names the field a request maps into", () => {
    expect(resolveFieldMappingTarget(nodes, TARGET_ID, "retries")).toEqual({
      targetName: "Send SMS",
      fieldLabel: "Retries",
    });
    expect(resolveFieldMappingTarget(nodes, TARGET_ID, "api_key")).toBeNull();
    expect(resolveFieldMappingTarget(nodes, "missing", "retries")).toBeNull();
    expect(
      resolveFieldMappingRequest(
        { mode: "field", nodeId: TARGET_ID, fieldName: "retries" },
        nodes,
        [],
      ),
    ).toBeNull();
  });

  it("lists each JSON or Table output that can feed the field", () => {
    const table = componentNode("Table-1", [
      { name: "rows", types: ["DataFrame"] },
    ]);
    const message = componentNode("Text-1", [
      { name: "text", types: ["Message"] },
    ]);

    const sources = listFieldMappingSources(
      [sourceNode(), message, table, targetNode()],
      [],
      TARGET_ID,
      "retries",
    );

    expect(
      sources.map(({ sourceName, outputLabel }) => [sourceName, outputLabel]),
    ).toEqual([
      ["Webhook", "Data"],
      ["Table-1", "rows"],
    ]);
    expect(sources[0].connection).toEqual(connectionTo("retries"));
    expect(sources[0].connection.sourceHandle).toBe(
      scapedJSONStringfy(SOURCE_HANDLE),
    );
  });

  it("leaves out a component that takes its input from the target", () => {
    // Send SMS already feeds the Webhook, so mapping back would close a loop.
    const back = {
      id: "back",
      source: TARGET_ID,
      target: SOURCE_ID,
      sourceHandle: "out",
      targetHandle: "in",
    } as EdgeType;
    const target = targetNode();
    target.data.node!.outputs = [
      { name: "sent", display_name: "Sent", types: ["Data"] },
    ] as never;

    expect(
      listFieldMappingSources(
        [sourceNode(), target],
        [back],
        TARGET_ID,
        "retries",
      ),
    ).toEqual([]);
  });

  it("offers nothing for a field that already receives a mapped field", () => {
    const edge = {
      ...mappedEdge("retries"),
      targetHandle: scapedJSONStringfy(
        getFieldTargetHandle(targetNode(), "retries")!,
      ),
    };

    expect(
      listFieldMappingSources(nodes, [edge], TARGET_ID, "retries"),
    ).toEqual([]);
  });

  it("offers nothing for a field that can't take a mapped value", () => {
    expect(listFieldMappingSources(nodes, [], TARGET_ID, "api_key")).toEqual(
      [],
    );
    expect(listFieldMappingSources(nodes, [], TARGET_ID, "missing")).toEqual(
      [],
    );
  });

  describe("outputs that show a handle", () => {
    const outputs = [
      { name: "first", types: ["Data"] },
      { name: "second", types: ["Data"] },
      { name: "secret", types: ["Data"], hidden: true },
    ];

    it("shows only the selected output when outputs share a handle", () => {
      expect(
        getOutputsWithHandles(componentNode("A", outputs)).map(
          ({ name }) => name,
        ),
      ).toEqual(["first"]);
      expect(
        getOutputsWithHandles(
          componentNode("A", outputs, { selected_output: "second" }),
        ).map(({ name }) => name),
      ).toEqual(["second"]);
    });

    it("shows every visible output of a component with grouped outputs", () => {
      const grouped = outputs.map((output) => ({
        ...output,
        group_outputs: true,
      }));

      expect(
        getOutputsWithHandles(componentNode("A", grouped)).map(
          ({ name }) => name,
        ),
      ).toEqual(["first", "second"]);
    });
  });
});
