import {
  connectionTo,
  mappedEdge,
  SOURCE_ID,
  sourceNode,
  TARGET_ID,
  targetNode,
} from "@/utils/__tests__/field-mapping-fixtures";
import { scapedJSONStringfy } from "@/utils/reactflowUtils";
import {
  fieldMappingAfterReconnect,
  findMappedEdge,
  resolveConnectionFieldMapping,
  resolveEdgeFieldMapping,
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
