import type { AllNodeType, FlowType } from "@/types/flow";
import { customStringify } from "@/utils/reactflowUtils";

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

import useFlowStore, { syncNodeTranslations } from "../flowStore";
import { useTypesStore } from "../typesStore";

type Output = { name: string; display_name: string; types: string[] };

const calculatorNode = (outputs: Output[]): AllNodeType =>
  ({
    id: "CalculatorComponent-1",
    type: "genericNode",
    position: { x: 0, y: 0 },
    data: {
      id: "CalculatorComponent-1",
      type: "CalculatorComponent",
      node: {
        display_name: "Calculator",
        description: "",
        template: {},
        outputs,
      },
    },
  }) as unknown as AllNodeType;

const TOOLSET: Output = {
  name: "component_as_tool",
  display_name: "Toolset",
  types: ["Tool"],
};

const loadCalculatorType = (outputs: Output[]) => {
  useTypesStore.setState({
    data: {
      tools: {
        CalculatorComponent: {
          display_name: "Calculator",
          description: "",
          template: {},
          outputs,
        },
      },
    },
    types: { CalculatorComponent: "tools" },
    templates: {},
    componentDisplayNames: {},
  } as never);
};

const savedFlow = (node: AllNodeType): FlowType =>
  ({
    id: "flow-1",
    name: "Simple Agent",
    description: "",
    data: { nodes: [node], edges: [], viewport: { x: 0, y: 0, zoom: 1 } },
  }) as unknown as FlowType;

const outputLabels = () =>
  useFlowStore
    .getState()
    .nodes[0].data.node?.outputs?.map((output) => output.display_name);

const isMarkedChanged = (saved: FlowType) =>
  customStringify(useFlowStore.getState().currentFlow) !==
  customStringify(saved);

describe("syncNodeTranslations output labels", () => {
  let autoSaveFlow: jest.Mock;

  beforeEach(() => {
    autoSaveFlow = jest.fn();
    useFlowStore.setState({
      nodes: [],
      edges: [],
      currentFlow: undefined,
      autoSaveFlow: autoSaveFlow as never,
    });
  });

  it("should_keep_the_toolset_label_when_a_tool_mode_flow_loads", () => {
    loadCalculatorType([{ name: "result", display_name: "Data", types: [] }]);

    useFlowStore.getState().resetFlow(savedFlow(calculatorNode([TOOLSET])));

    expect(outputLabels()).toEqual(["Toolset"]);
  });

  it("should_not_mark_a_loaded_tool_mode_flow_changed_or_autosave_it", () => {
    loadCalculatorType([{ name: "result", display_name: "Data", types: [] }]);
    const saved = savedFlow(calculatorNode([TOOLSET]));

    useFlowStore.getState().resetFlow(saved);
    // Any later write of the canvas (here an unchanged node) is what surfaced
    // the sync's rewrite as an unsaved change.
    useFlowStore
      .getState()
      .setNode("CalculatorComponent-1", (node) => node, false, undefined, {
        autoSave: false,
      });

    expect(isMarkedChanged(saved)).toBe(false);
    expect(autoSaveFlow).not.toHaveBeenCalled();
  });

  it("should_mark_the_flow_changed_when_the_user_edits_it_after_load", () => {
    loadCalculatorType([{ name: "result", display_name: "Data", types: [] }]);
    const saved = savedFlow(calculatorNode([TOOLSET]));
    useFlowStore.getState().resetFlow(saved);

    useFlowStore.getState().setNode("CalculatorComponent-1", (node) => ({
      ...node,
      data: {
        ...node.data,
        node: { ...node.data.node!, display_name: "My calculator" },
      },
    }));

    expect(isMarkedChanged(saved)).toBe(true);
    expect(autoSaveFlow).toHaveBeenCalledTimes(1);
  });

  it("should_translate_an_output_label_when_the_language_changes", () => {
    useFlowStore.setState({
      nodes: [
        calculatorNode([{ name: "result", display_name: "Data", types: [] }]),
      ],
    });
    loadCalculatorType([{ name: "result", display_name: "Datos", types: [] }]);

    syncNodeTranslations();

    expect(outputLabels()).toEqual(["Datos"]);
  });

  it("should_give_each_output_its_own_label_when_the_order_differs", () => {
    useFlowStore.setState({
      nodes: [
        calculatorNode([
          { name: "result", display_name: "Data", types: [] },
          { name: "text", display_name: "Text", types: [] },
        ]),
      ],
    });
    loadCalculatorType([
      { name: "text", display_name: "Texto", types: [] },
      { name: "result", display_name: "Datos", types: [] },
    ]);

    syncNodeTranslations();

    expect(outputLabels()).toEqual(["Datos", "Texto"]);
  });
});
