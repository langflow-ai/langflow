import type { AllNodeType } from "@/types/flow";

jest.mock("@xyflow/react", () => ({
  addEdge: jest.fn(),
  applyEdgeChanges: jest.fn((_changes, edges) => edges),
  applyNodeChanges: jest.fn((_changes, nodes) => nodes),
}));

jest.mock("../../i18n", () => ({
  __esModule: true,
  default: { t: jest.fn((key: string) => key) },
}));

jest.mock("../alertStore", () => ({
  __esModule: true,
  default: {
    getState: () => ({ setErrorData: jest.fn(), setSuccessData: jest.fn() }),
  },
}));

jest.mock("../flowsManagerStore", () => ({
  __esModule: true,
  default: {
    getState: () => ({ currentFlowId: "flow-1", setCurrentFlow: jest.fn() }),
  },
}));

jest.mock("../tweaksStore", () => ({
  useTweaksStore: { getState: () => ({ initialSetup: jest.fn() }) },
}));

jest.mock("@/CustomNodes/helpers/check-code-validity", () => ({
  checkCodeValidity: jest.fn(() => null),
}));

import useFlowStore, { syncNodeTranslations } from "../flowStore";
import { useTypesStore } from "../typesStore";

const makeTypeConvertNode = (
  outputs: Array<{ name: string; display_name: string; info?: string }>,
): AllNodeType =>
  ({
    id: "TypeConverterComponent-1",
    type: "genericNode",
    position: { x: 0, y: 0 },
    data: {
      id: "TypeConverterComponent-1",
      type: "TypeConverterComponent",
      node: {
        display_name: "Type Convert",
        description: "Convert between different types",
        template: {},
        outputs,
      },
    },
  }) as unknown as AllNodeType;

const loadTypeConvertDef = (
  outputs: Array<{ name: string; display_name: string; info?: string }>,
) => {
  useTypesStore.setState({
    data: {
      processing: {
        TypeConverterComponent: {
          display_name: "Type Convert",
          description: "Convert between different types",
          template: {},
          outputs,
        },
      },
    },
    types: { TypeConverterComponent: "processing" },
    templates: {},
    componentDisplayNames: {},
  } as never);
};

describe("syncNodeTranslations output labels", () => {
  it("preserves dynamic output label when saved output name differs from default output at same index (#17097)", () => {
    useFlowStore.setState({
      nodes: [
        makeTypeConvertNode([
          { name: "data_output", display_name: "JSON Output" },
        ]),
      ],
    });
    loadTypeConvertDef([
      { name: "message_output", display_name: "Message Output" },
    ]);

    syncNodeTranslations();

    const outputs = useFlowStore.getState().nodes[0].data.node?.outputs;
    expect(outputs).toHaveLength(1);
    expect(outputs?.[0].name).toBe("data_output");
    expect(outputs?.[0].display_name).toBe("JSON Output");
  });

  it("updates output display_name and info when output name matches regardless of index", () => {
    useFlowStore.setState({
      nodes: [
        makeTypeConvertNode([
          { name: "data_output", display_name: "JSON Output", info: "old" },
        ]),
      ],
    });
    loadTypeConvertDef([
      { name: "message_output", display_name: "消息输出", info: "msg" },
      { name: "data_output", display_name: "JSON 输出", info: "json" },
    ]);

    syncNodeTranslations();

    const outputs = useFlowStore.getState().nodes[0].data.node?.outputs;
    expect(outputs?.[0].name).toBe("data_output");
    expect(outputs?.[0].display_name).toBe("JSON 输出");
    expect(outputs?.[0].info).toBe("json");
  });
});
