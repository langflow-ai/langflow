import useAutoConvertStore from "@/stores/autoConvertStore";
import useFlowStore from "@/stores/flowStore";
import type { APIClassType } from "@/types/api";
import type { AllNodeType, ConvertibleType, EdgeType } from "@/types/flow";
import { buildEdgeData, resolveAutoConvert } from "../auto-convert";
import {
  insertTypeConvert,
  TYPE_CONVERT_COMPONENT,
} from "../insert-type-convert";
import {
  cleanEdges,
  getHandleId,
  isValidConnection,
  scapedJSONStringfy,
} from "../reactflowUtils";

jest.mock("@/stores/darkStore", () => ({
  useDarkStore: { getState: () => ({ dark: false }) },
}));

const source = (types: string[], name = "out") => ({
  dataType: "Source",
  id: "source",
  name,
  output_types: types,
});
const target = (inputTypes: string[], type = "str") => ({
  type,
  fieldName: "in",
  id: "target",
  inputTypes,
});

const nodes = (
  outputType: string,
  inputTypes: string[],
  { list = false, allowsLoop = false, templateType = "Component" } = {},
): AllNodeType[] =>
  [
    {
      id: "source",
      type: "genericNode",
      position: { x: 0, y: 0 },
      measured: { width: 320, height: 200 },
      data: {
        id: "source",
        type: "Source",
        node: {
          display_name: "Source",
          template: { _type: templateType },
          outputs: [
            {
              name: "out",
              types: [outputType],
              selected: outputType,
              allows_loop: allowsLoop,
            },
          ],
        },
      },
    },
    {
      id: "target",
      type: "genericNode",
      position: { x: 400, y: 100 },
      data: {
        id: "target",
        type: "Target",
        node: {
          display_name: "Target",
          template: {
            _type: "Component",
            in: { type: "str", input_types: inputTypes, list, show: true },
          },
          outputs: [],
        },
      },
    },
  ] as unknown as AllNodeType[];

const connection = (outputType: string, inputTypes: string[]) => ({
  source: "source",
  target: "target",
  sourceHandle: scapedJSONStringfy(source([outputType])),
  targetHandle: scapedJSONStringfy(target(inputTypes)),
});

const edge = (
  outputType: string,
  inputTypes: string[],
  to?: ConvertibleType,
): EdgeType => {
  const { sourceHandle, targetHandle } = connection(outputType, inputTypes);
  return {
    id: getHandleId("source", sourceHandle, "target", targetHandle),
    source: "source",
    target: "target",
    sourceHandle,
    targetHandle,
    data: {
      sourceHandle: source([outputType]),
      targetHandle: target(inputTypes),
      ...(to && { autoConvert: { version: 1 as const, to } }),
    },
  };
};

beforeEach(() => {
  localStorage.clear();
  useAutoConvertStore.setState({
    enabled: true,
    introSeen: false,
    introEdgeId: null,
  });
});

describe("resolveAutoConvert", () => {
  it.each([
    ["Table", ["Message"], "Message"],
    ["DataFrame", ["Message"], "Message"],
    ["Message", ["Data"], "JSON"],
    ["JSON", ["DataFrame"], "Table"],
    // The type that keeps the most structure wins.
    ["Table", ["Message", "JSON"], "JSON"],
    ["Message", ["Table", "JSON"], "JSON"],
  ])("converts %s into an input that takes %j", (from, accepted, to) => {
    expect(resolveAutoConvert(source([from]), target(accepted))).toEqual({
      version: 1,
      to,
    });
  });

  it.each([
    ["a matching type", ["Message"], ["Message", "JSON"]],
    ["a renamed type", ["DataFrame"], ["Table"]],
    ["another source type", ["LanguageModel"], ["Message"]],
    ["another target type", ["Message"], ["LanguageModel"]],
    ["no input types", ["Message"], []],
  ])("leaves %s alone", (_, from, accepted) => {
    expect(resolveAutoConvert(source(from), target(accepted))).toBeUndefined();
  });

  it("leaves loop connections and legacy components alone", () => {
    const loopInput = { ...target([]), output_types: ["Message"] };
    expect(resolveAutoConvert(source(["Table"]), loopInput)).toBeUndefined();

    for (const options of [{ allowsLoop: true }, { templateType: "llm" }]) {
      const [node] = nodes("Table", ["Message"], options);
      expect(
        resolveAutoConvert(source(["Table"]), target(["Message"]), node),
      ).toBeUndefined();
    }
  });
});

describe("isValidConnection", () => {
  it("allows a convertible connection only while the setting is on", () => {
    const flow = nodes("Table", ["Message"]);
    const link = connection("Table", ["Message"]);

    expect(isValidConnection(link, flow, [])).toBe(true);
    useAutoConvertStore.getState().setEnabled(false);
    expect(isValidConnection(link, flow, [])).toBe(false);
    expect(localStorage.getItem("langflow_auto_convert_enabled")).toBe("false");
  });

  it("still refuses a second connection into a single input", () => {
    const flow = nodes("Table", ["Message"]);
    const link = connection("Table", ["Message"]);

    expect(
      isValidConnection(link, flow, [edge("Table", ["Message"], "Message")]),
    ).toBe(false);
  });
});

describe("cleanEdges", () => {
  it("keeps a conversion on an unchanged edge", () => {
    const { edges, brokenEdges } = cleanEdges(nodes("Table", ["Message"]), [
      edge("Table", ["Message"], "Message"),
    ]);

    expect(brokenEdges).toEqual([]);
    expect(edges[0].data?.autoConvert).toEqual({ version: 1, to: "Message" });
  });

  it("drops the conversion once the types match", () => {
    const { edges } = cleanEdges(nodes("Message", ["Message"]), [
      edge("Message", ["Message"], "Message"),
    ]);

    expect(edges).toHaveLength(1);
    expect(edges[0].data).not.toHaveProperty("autoConvert");
  });

  it("picks another conversion when the input stops taking the old one", () => {
    const { edges } = cleanEdges(nodes("Table", ["JSON"]), [
      edge("Table", ["Message", "JSON"], "Message"),
    ]);

    expect(edges[0].data?.autoConvert?.to).toBe("JSON");
  });
});

describe("onConnect", () => {
  const connect = (from: string, accepted: string[]) => {
    useFlowStore.setState({ nodes: nodes(from, accepted), edges: [] });
    useFlowStore.getState().onConnect(connection(from, accepted));
    return useFlowStore.getState().edges[0];
  };

  it("stores the conversion and opens the explanation until dismissed", () => {
    const added = connect("Table", ["Message"]);
    expect(added.data?.autoConvert).toEqual({ version: 1, to: "Message" });
    expect(useAutoConvertStore.getState().introEdgeId).toBe(added.id);

    useAutoConvertStore.getState().markIntroSeen();
    connect("Table", ["Message"]);
    expect(useAutoConvertStore.getState().introEdgeId).toBeNull();
  });

  it("adds nothing to a matching connection", () => {
    expect(connect("Message", ["Message"]).data).not.toHaveProperty(
      "autoConvert",
    );
    expect(useAutoConvertStore.getState().introEdgeId).toBeNull();
  });
});

describe("insertTypeConvert", () => {
  const template = {
    display_name: "Type Convert",
    template: {
      _type: "Component",
      input_data: {
        type: "other",
        input_types: ["Message", "Data", "JSON", "DataFrame", "Table"],
        show: true,
      },
      output_type: { type: "tab", value: "Message", show: true },
    },
    outputs: [
      { name: "message_output", types: ["Message"], selected: "Message" },
      { name: "data_output", types: ["JSON"], selected: "JSON" },
      { name: "dataframe_output", types: ["Table"], selected: "Table" },
    ],
  } as unknown as APIClassType;

  it("wires the component inline with edges the canvas accepts", () => {
    const original = edge("Table", ["JSON"], "JSON");
    const next = insertTypeConvert(
      original.id,
      nodes("Table", ["JSON"]),
      [original],
      template,
    )!;
    const converter = next.nodes[2];

    expect(converter.data.type).toBe(TYPE_CONVERT_COMPONENT);
    expect(
      (converter.data.node as APIClassType).template.output_type.value,
    ).toBe("JSON");
    expect(next.edges.map((e) => [e.source, e.target])).toEqual([
      ["source", converter.id],
      [converter.id, "target"],
    ]);
    const cleaned = cleanEdges(next.nodes, next.edges);
    expect(cleaned.brokenEdges).toEqual([]);
    expect(cleaned.edges.map((e) => e.data?.autoConvert)).toEqual([
      undefined,
      undefined,
    ]);
    // The palette's own copy is untouched.
    expect(template.template.output_type.value).toBe("Message");
    expect(template.outputs).toHaveLength(3);
  });

  it("makes room between nodes that are close together", () => {
    const original = edge("Table", ["JSON"], "JSON");
    const next = insertTypeConvert(
      original.id,
      nodes("Table", ["JSON"]),
      [original],
      template,
    )!;
    const [from, to, converter] = next.nodes;

    expect(converter.position.x).toBeGreaterThan(from.position.x + 320);
    expect(converter.position.x + 192).toBeLessThan(to.position.x);
  });

  it("does nothing without a conversion or the component", () => {
    const flow = nodes("Table", ["JSON"]);
    const plain = edge("Table", ["JSON"]);
    const converting = edge("Table", ["JSON"], "JSON");

    expect(insertTypeConvert(plain.id, flow, [plain], template)).toBeNull();
    expect(
      insertTypeConvert(converting.id, flow, [converting], undefined),
    ).toBeNull();
  });
});

describe("buildEdgeData", () => {
  it("adds the key only when the value is converted", () => {
    expect(
      buildEdgeData(source(["Table"]), target(["Table"]), []),
    ).not.toHaveProperty("autoConvert");
  });
});
