import { act, renderHook, waitFor } from "@testing-library/react";
import { v5 as uuidv5 } from "uuid";
import { queryClient } from "@/contexts";
import { getGlobalVariablesQueryKey } from "@/controllers/API/queries/variables";

// Mock all the complex dependencies
jest.mock("@xyflow/react", () => ({
  addEdge: jest.fn(),
  applyEdgeChanges: jest.fn((changes, edges) => edges),
  applyNodeChanges: jest.fn((changes, nodes) => nodes),
}));

jest.mock("lodash", () => ({
  cloneDeep: jest.fn((obj) => JSON.parse(JSON.stringify(obj))),
  zip: jest.fn(),
}));

jest.mock("@/CustomNodes/helpers/check-code-validity", () => ({
  ...jest.requireActual("@/CustomNodes/helpers/check-code-validity"),
  checkCodeValidity: jest.fn(),
}));

jest.mock("../../i18n", () => {
  const i18n = jest
    .requireActual<{
      createInstance: () => import("react-i18next").I18nextProviderProps["i18n"];
    }>("i18next")
    .createInstance();
  void i18n.init({
    lng: "en",
    fallbackLng: "en",
    initImmediate: false,
    resources: {
      en: { translation: jest.requireActual("../../locales/en.json") },
      fr: { translation: jest.requireActual("../../locales/fr.json") },
    },
    interpolation: { escapeValue: false },
  });
  return {
    __esModule: true,
    default: {
      t: jest.fn((key: string, options?: Record<string, unknown>) =>
        /^errors\.(retired|outdated)/.test(key) ? i18n.t(key, options) : key,
      ),
      changeLanguage: i18n.changeLanguage.bind(i18n),
    },
  };
});

jest.mock("@/customization/feature-flags", () => ({
  ENABLE_DATASTAX_LANGFLOW: false,
}));

jest.mock("@/customization/utils/analytics", () => ({
  track: jest.fn(),
  trackDataLoaded: jest.fn(),
  trackFlowBuild: jest.fn(),
}));

const mockSetNoticeData = jest.fn();
const mockSetErrorData = jest.fn();
const mockCheckFlowVersion = jest.fn(
  async (_flowId: string, _userId: string | null) => ({ outcome: "current" }),
);

jest.mock("@/hooks/flows/use-check-flow-version", () => ({
  checkFlowVersion: (flowId: string, userId: string | null) =>
    mockCheckFlowVersion(flowId, userId),
}));

// Mock all store dependencies
jest.mock("../alertStore", () => ({
  __esModule: true,
  default: {
    getState: () => ({
      setErrorData: mockSetErrorData,
      setSuccessData: jest.fn(),
      setNoticeData: mockSetNoticeData,
    }),
  },
}));

jest.mock("../darkStore", () => ({
  useDarkStore: {
    getState: () => ({
      refreshStars: jest.fn(),
    }),
  },
}));

jest.mock("../flowsManagerStore", () => {
  const state: {
    currentFlow: { id: string; name: string } | undefined;
    currentFlowId: string | undefined;
  } = {
    currentFlow: undefined,
    currentFlowId: undefined,
  };
  return {
    __esModule: true,
    default: {
      getState: () => ({
        ...state,
        setCurrentFlow: jest.fn(),
        takeSnapshot: jest.fn(),
      }),
      __setCurrentFlow: (flow: { id: string; name: string } | undefined) => {
        state.currentFlow = flow;
        state.currentFlowId = flow?.id;
      },
    },
  };
});

let mockGlobalVariablesEntries: string[] | undefined;
let mockUnavailableFields: Record<string, string> | undefined;

jest.mock("../globalVariablesStore/globalVariables", () => ({
  useGlobalVariablesStore: {
    getState: () => ({
      globalVariablesEntries: mockGlobalVariablesEntries,
      unavailableFields: mockUnavailableFields,
    }),
  },
}));

jest.mock("../tweaksStore", () => ({
  useTweaksStore: {
    getState: () => ({
      tweaks: {},
    }),
  },
}));

let mockTemplates: Record<string, unknown> = {};

jest.mock("../typesStore", () => ({
  useTypesStore: {
    getState: () => ({
      templates: mockTemplates,
      types: {},
    }),
  },
}));

// Mock utility functions
jest.mock("@/utils/utils", () => ({
  brokenEdgeMessage: jest.fn(),
}));

// runFlowAGUI is exercised end-to-end in its own bridge tests; here we just
// need a controllable replacement so the buildFlow integration can be tested
// without touching the network.
jest.mock("@/controllers/API/agui/run-flow-bridge", () => ({
  runFlowAGUI: jest.fn(),
  runFlowHITL: jest.fn(),
}));

// Keep reactflowUtils' real behaviour for the rest of the suite; only flip
// validateNodes / validateEdge to no-ops so the buildFlow analytics tests can
// reach the runFlowAGUI call with an empty (test-fixture) graph.
// reactflowUtils and flowStore import each other, so this factory runs twice and the store
// and the test get different module objects. Both delegate to one validateNodes mock.
const mockValidateNodes = jest.fn((..._args: unknown[]): unknown[] => []);
jest.mock("../../utils/reactflowUtils", () => {
  const actual = jest.requireActual("../../utils/reactflowUtils");
  return {
    ...actual,
    validateNodes: (...args: unknown[]) => mockValidateNodes(...args),
    validateEdge: jest.fn(() => []),
  };
});

// Note: Some utility modules may not exist in test environment
// The store should handle missing utilities gracefully

import { applyEdgeChanges } from "@xyflow/react";
import { checkCodeValidity } from "@/CustomNodes/helpers/check-code-validity";
import type {
  APIClassType,
  LogsLogType,
  VertexBuildTypeAPI,
} from "@/types/api";
import type { AllNodeType, EdgeType, FlowType } from "@/types/flow";
import i18n from "../../i18n";
import fr from "../../locales/fr.json";
import { scapedJSONStringfy } from "../../utils/reactflowUtils";
import useAlertStore from "../alertStore";
import useAuthStore from "../authStore";
import useFlowStore, {
  completeNodeUpdate,
  recomputeComponentsToUpdateIfNeeded,
  registerNodeUpdate,
  waitForNodeUpdates,
} from "../flowStore";
import { useUtilityStore } from "../utilityStore";

const { checkCodeValidity: realCheckCodeValidity } = jest.requireActual(
  "@/CustomNodes/helpers/check-code-validity",
) as typeof import("@/CustomNodes/helpers/check-code-validity");

// Chroma DB as 1.13 ships it: retired, with Knowledge as its replacement.
const retiredChromaTemplates = {
  Chroma: {
    template: { code: { type: "code", value: "NEW" } },
    outputs: [],
    retired_in: "1.13.0",
    replacement: ["files_and_knowledge.Knowledge"],
  },
  Knowledge: { display_name: "Knowledge", template: {}, outputs: [] },
};

const chromaNode = (code: string, edited = false) =>
  ({
    id: "chroma-1",
    type: "genericNode",
    position: { x: 0, y: 0 },
    data: {
      id: "chroma-1",
      type: "Chroma",
      node: {
        display_name: "Chroma DB",
        template: { code: { type: "code", value: code } },
        outputs: [],
        edited,
      },
    },
  }) as unknown as AllNodeType;

describe("useFlowStore", () => {
  // Mock data
  const mockNode: AllNodeType = {
    id: "node-1",
    type: "genericNode",
    position: { x: 100, y: 100 },
    data: {
      type: "TestComponent",
      node: {
        display_name: "Test Node",
        icon: "test-icon",
      },
    },
  } as AllNodeType;

  const _mockEdge: EdgeType = {
    id: "edge-1",
    source: "node-1",
    target: "node-2",
  } as EdgeType;

  const createCredentialNode = (value: string): AllNodeType => ({
    id: "credential-node",
    type: "genericNode",
    position: { x: 0, y: 0 },
    data: {
      id: "credential-node",
      type: "CredentialComponent",
      node: {
        description: "",
        display_name: "Credential",
        documentation: "",
        template: {
          api_key: {
            display_name: "API Key",
            type: "str",
            required: false,
            list: false,
            show: true,
            readonly: false,
            load_from_db: true,
            value,
          },
        },
      },
    },
  });

  beforeEach(() => {
    // Clear all mocks
    jest.clearAllMocks();
    void i18n.changeLanguage("en");
    queryClient.clear();
    mockGlobalVariablesEntries = undefined;
    mockUnavailableFields = undefined;

    // Reset store state to basics
    act(() => {
      mockTemplates = {};
      useUtilityStore.setState({
        blockedComponentTypes: new Set<string>(),
        allowCustomComponents: true,
        retiredComponents: {},
        substituteOutdatedComponentCode: true,
      });
      useFlowStore.setState({
        playgroundPage: false,
        positionDictionary: {},
        componentsToUpdate: [],
        onFlowPage: false,
        flowState: undefined,
        flowBuildStatus: {},
        nodes: [],
        edges: [],
        isBuilding: false,
        isPending: true,
        reactFlowInstance: null,
        lastCopiedSelection: null,
        flowPool: {},
        inputs: [],
        outputs: [],
        hasIO: false,
      });
    });
  });

  describe("initial state", () => {
    it("should initialize with correct default values", () => {
      const { result } = renderHook(() => useFlowStore());

      expect(result.current.playgroundPage).toBe(false);
      expect(result.current.positionDictionary).toEqual({});
      expect(result.current.componentsToUpdate).toEqual([]);
      expect(result.current.onFlowPage).toBe(false);
      expect(result.current.nodes).toEqual([]);
      expect(result.current.edges).toEqual([]);
      expect(result.current.isBuilding).toBe(false);
      expect(result.current.isPending).toBe(true);
      expect(result.current.inputs).toEqual([]);
      expect(result.current.outputs).toEqual([]);
      expect(result.current.hasIO).toBe(false);
    });
  });

  describe("scoped global variables", () => {
    it("preserves a project-only credential when copying and pasting within its flow", () => {
      const flowsManager = jest.requireMock("../flowsManagerStore") as {
        default: {
          __setCurrentFlow: (
            flow: { id: string; name: string } | undefined,
          ) => void;
        };
      };
      flowsManager.default.__setCurrentFlow({
        id: "project-flow",
        name: "Project Flow",
      });
      mockGlobalVariablesEntries = ["GLOBAL_KEY"];
      mockUnavailableFields = {};
      queryClient.setQueryData(
        getGlobalVariablesQueryKey({ flowId: "project-flow" }),
        [
          {
            id: "project-variable",
            name: "PROJECT_KEY",
            type: "Credential",
            default_fields: ["API Key"],
          },
        ],
      );

      act(() => {
        useFlowStore.setState({ currentFlow: undefined });
        useFlowStore
          .getState()
          .paste(
            { nodes: [createCredentialNode("PROJECT_KEY")], edges: [] },
            { x: 0, y: 0, paneX: 1, paneY: 1 },
          );
      });

      const pastedField =
        useFlowStore.getState().nodes[0].data.node?.template.api_key;
      expect(pastedField?.value).toBe("PROJECT_KEY");
      expect(pastedField?.load_from_db).toBe(true);
      flowsManager.default.__setCurrentFlow(undefined);
    });

    it("does not treat global or sibling-flow snapshots as authoritative", () => {
      const flowsManager = jest.requireMock("../flowsManagerStore") as {
        default: {
          __setCurrentFlow: (
            flow: { id: string; name: string } | undefined,
          ) => void;
        };
      };
      flowsManager.default.__setCurrentFlow({
        id: "target-flow",
        name: "Target Flow",
      });
      mockGlobalVariablesEntries = ["GLOBAL_KEY"];
      mockUnavailableFields = { System: "GLOBAL_KEY" };
      queryClient.setQueryData(getGlobalVariablesQueryKey(), [
        {
          id: "global-variable",
          name: "GLOBAL_KEY",
          type: "Credential",
          default_fields: ["System"],
        },
      ]);
      queryClient.setQueryData(
        getGlobalVariablesQueryKey({ flowId: "sibling-flow" }),
        [
          {
            id: "sibling-variable",
            name: "SIBLING_KEY",
            type: "Credential",
            default_fields: ["API Key"],
          },
        ],
      );

      act(() => {
        useFlowStore.setState({ currentFlow: undefined });
        useFlowStore
          .getState()
          .paste(
            { nodes: [createCredentialNode("PROJECT_KEY")], edges: [] },
            { x: 0, y: 0, paneX: 1, paneY: 1 },
          );
      });

      const pastedField =
        useFlowStore.getState().nodes[0].data.node?.template.api_key;
      expect(pastedField?.value).toBe("PROJECT_KEY");
      expect(pastedField?.load_from_db).toBe(true);
      flowsManager.default.__setCurrentFlow(undefined);
    });

    it("uses an exact empty flow snapshot to clear invalid references", () => {
      const flowsManager = jest.requireMock("../flowsManagerStore") as {
        default: {
          __setCurrentFlow: (
            flow: { id: string; name: string } | undefined,
          ) => void;
        };
      };
      flowsManager.default.__setCurrentFlow({
        id: "target-flow",
        name: "Target Flow",
      });
      mockGlobalVariablesEntries = ["PROJECT_KEY"];
      mockUnavailableFields = { "API Key": "PROJECT_KEY" };
      queryClient.setQueryData(
        getGlobalVariablesQueryKey({ flowId: "target-flow" }),
        [],
      );

      act(() => {
        useFlowStore.setState({ currentFlow: undefined });
        useFlowStore
          .getState()
          .paste(
            { nodes: [createCredentialNode("PROJECT_KEY")], edges: [] },
            { x: 0, y: 0, paneX: 1, paneY: 1 },
          );
      });

      const pastedField =
        useFlowStore.getState().nodes[0].data.node?.template.api_key;
      expect(pastedField?.value).toBe("");
      expect(pastedField?.load_from_db).toBe(false);
      flowsManager.default.__setCurrentFlow(undefined);
    });

    it("does not trust invalidated flow-scoped credentials during paste", () => {
      const flowsManager = jest.requireMock("../flowsManagerStore") as {
        default: {
          __setCurrentFlow: (
            flow: { id: string; name: string } | undefined,
          ) => void;
        };
      };
      flowsManager.default.__setCurrentFlow({
        id: "target-flow",
        name: "Target Flow",
      });
      const scopedKey = getGlobalVariablesQueryKey({ flowId: "target-flow" });
      queryClient.setQueryData(scopedKey, []);
      void queryClient.invalidateQueries({
        queryKey: scopedKey,
        refetchType: "none",
      });

      act(() => {
        useFlowStore.setState({ currentFlow: undefined });
        useFlowStore
          .getState()
          .paste(
            { nodes: [createCredentialNode("PROJECT_KEY")], edges: [] },
            { x: 0, y: 0, paneX: 1, paneY: 1 },
          );
      });

      const pastedField =
        useFlowStore.getState().nodes[0].data.node?.template.api_key;
      expect(pastedField?.value).toBe("PROJECT_KEY");
      expect(pastedField?.load_from_db).toBe(true);
      flowsManager.default.__setCurrentFlow(undefined);
    });

    it("does not trust a flow-scoped credential snapshot during refetch", () => {
      const flowsManager = jest.requireMock("../flowsManagerStore") as {
        default: {
          __setCurrentFlow: (
            flow: { id: string; name: string } | undefined,
          ) => void;
        };
      };
      flowsManager.default.__setCurrentFlow({
        id: "target-flow",
        name: "Target Flow",
      });
      const scopedKey = getGlobalVariablesQueryKey({ flowId: "target-flow" });
      queryClient.setQueryData(scopedKey, []);
      const scopedQuery = queryClient.getQueryCache().find({
        queryKey: scopedKey,
      });
      scopedQuery?.setState({
        ...scopedQuery.state,
        fetchStatus: "fetching",
      });

      act(() => {
        useFlowStore.setState({ currentFlow: undefined });
        useFlowStore
          .getState()
          .paste(
            { nodes: [createCredentialNode("PROJECT_KEY")], edges: [] },
            { x: 0, y: 0, paneX: 1, paneY: 1 },
          );
      });

      const pastedField =
        useFlowStore.getState().nodes[0].data.node?.template.api_key;
      expect(pastedField?.value).toBe("PROJECT_KEY");
      expect(pastedField?.load_from_db).toBe(true);
      flowsManager.default.__setCurrentFlow(undefined);
    });
  });

  describe("playground page management", () => {
    it("should set playground page state", () => {
      const { result } = renderHook(() => useFlowStore());

      act(() => {
        result.current.setPlaygroundPage(true);
      });

      expect(result.current.playgroundPage).toBe(true);

      act(() => {
        result.current.setPlaygroundPage(false);
      });

      expect(result.current.playgroundPage).toBe(false);
    });
  });

  describe("position dictionary management", () => {
    it("should set position dictionary", () => {
      const { result } = renderHook(() => useFlowStore());
      const mockDict = { 100: 200, 300: 400 };

      act(() => {
        result.current.setPositionDictionary(mockDict);
      });

      expect(result.current.positionDictionary).toEqual(mockDict);
    });

    it("should check if position is available", () => {
      const { result } = renderHook(() => useFlowStore());

      // Set a position in dictionary
      act(() => {
        result.current.setPositionDictionary({ 100: 200 });
      });

      // Position should not be available if it exists in dictionary
      expect(result.current.isPositionAvailable({ x: 100, y: 200 })).toBe(
        false,
      );

      // Position should be available if it doesn't exist
      expect(result.current.isPositionAvailable({ x: 150, y: 250 })).toBe(true);
    });
  });

  describe("flow page management", () => {
    it("should set on flow page state", () => {
      const { result } = renderHook(() => useFlowStore());

      act(() => {
        result.current.setOnFlowPage(true);
      });

      expect(result.current.onFlowPage).toBe(true);

      act(() => {
        result.current.setOnFlowPage(false);
      });

      expect(result.current.onFlowPage).toBe(false);
    });
  });

  describe("components to update management", () => {
    it("should set components to update with array", () => {
      const { result } = renderHook(() => useFlowStore());
      const mockComponents = [
        {
          id: "comp-1",
          icon: "icon-1",
          display_name: "Component 1",
          outdated: true,
          blocked: false,
          breakingChange: false,
          userEdited: true,
        },
      ];

      act(() => {
        result.current.setComponentsToUpdate(mockComponents);
      });

      expect(result.current.componentsToUpdate).toEqual(mockComponents);
    });

    it("should set components to update with function", () => {
      const { result } = renderHook(() => useFlowStore());
      const initialComponents = [
        {
          id: "comp-1",
          icon: "icon-1",
          display_name: "Component 1",
          outdated: true,
          blocked: false,
          breakingChange: false,
          userEdited: true,
        },
      ];

      // Set initial state
      act(() => {
        result.current.setComponentsToUpdate(initialComponents);
      });

      // Update with function
      act(() => {
        result.current.setComponentsToUpdate((prev) => [
          ...prev,
          {
            id: "comp-2",
            icon: "icon-2",
            display_name: "Component 2",
            outdated: false,
            blocked: false,
            breakingChange: true,
            userEdited: false,
          },
        ]);
      });

      expect(result.current.componentsToUpdate).toHaveLength(2);
    });
  });

  describe("inputs and outputs management", () => {
    it("should set inputs", () => {
      const { result } = renderHook(() => useFlowStore());
      const mockInputs = [{ name: "input1", type: "text" }];

      act(() => {
        result.current.setInputs(mockInputs);
      });

      expect(result.current.inputs).toEqual(mockInputs);
    });

    it("should set outputs", () => {
      const { result } = renderHook(() => useFlowStore());
      const mockOutputs = [{ name: "output1", type: "text" }];

      act(() => {
        result.current.setOutputs(mockOutputs);
      });

      expect(result.current.outputs).toEqual(mockOutputs);
    });

    it("should set hasIO state", () => {
      const { result } = renderHook(() => useFlowStore());

      act(() => {
        result.current.setHasIO(true);
      });

      expect(result.current.hasIO).toBe(true);

      act(() => {
        result.current.setHasIO(false);
      });

      expect(result.current.hasIO).toBe(false);
    });
  });

  describe("flow pool management", () => {
    it("should set flow pool", () => {
      const { result } = renderHook(() => useFlowStore());
      const mockFlowPool = { flow1: { id: "flow1", data: {} } };

      act(() => {
        result.current.setFlowPool(mockFlowPool);
      });

      expect(result.current.flowPool).toEqual(mockFlowPool);
    });
  });

  describe("build management", () => {
    it("should handle building state", () => {
      const { result } = renderHook(() => useFlowStore());

      // Test that isBuilding can be read (setter is internal)
      expect(result.current.isBuilding).toBe(false);
    });

    it("should handle stop building", () => {
      const { result } = renderHook(() => useFlowStore());

      // Mock the buildController
      const mockAbort = jest.fn();
      act(() => {
        useFlowStore.setState({
          buildController: { abort: mockAbort },
          updateEdgesRunningByNodes: jest.fn(),
          revertBuiltStatusFromBuilding: jest.fn(),
          nodes: [mockNode],
        });
      });

      act(() => {
        result.current.stopBuilding();
      });

      expect(mockAbort).toHaveBeenCalled();
      expect(result.current.isBuilding).toBe(false);
    });
  });

  describe("reactflow integration", () => {
    it("should handle nodes change", () => {
      const { result } = renderHook(() => useFlowStore());
      const mockChanges = [{ id: "node-1", type: "position" as const }];

      act(() => {
        result.current.onNodesChange(mockChanges);
      });

      // Verify that applyNodeChanges would be called
      expect(result.current.nodes).toBeDefined();
    });

    it("should handle edges change", () => {
      const { result } = renderHook(() => useFlowStore());
      const mockChanges = [{ id: "edge-1", type: "remove" as const }];

      act(() => {
        result.current.onEdgesChange(mockChanges);
      });

      // Verify that applyEdgeChanges would be called
      expect(result.current.edges).toBeDefined();
    });

    it("should handle fitViewNode when reactFlowInstance exists", () => {
      const { result } = renderHook(() => useFlowStore());
      const mockFitView = jest.fn();

      act(() => {
        useFlowStore.setState({
          reactFlowInstance: { fitView: mockFitView },
          nodes: [mockNode],
        });
      });

      act(() => {
        result.current.fitViewNode("node-1");
      });

      expect(mockFitView).toHaveBeenCalledWith({ nodes: [{ id: "node-1" }] });
    });

    it("should not call fitView when reactFlowInstance is null", () => {
      const { result } = renderHook(() => useFlowStore());

      // Should not throw when reactFlowInstance is null
      expect(() => {
        act(() => {
          result.current.fitViewNode("node-1");
        });
      }).not.toThrow();
    });
  });

  describe("tool mode management", () => {
    it("should handle updateToolMode method existence", () => {
      const { result } = renderHook(() => useFlowStore());

      // Just verify the method exists
      expect(typeof result.current.updateToolMode).toBe("function");

      // Note: updateToolMode throws error if node doesn't exist, which is expected behavior
      // We test that the method exists and can be called (error handling is part of the store logic)
    });
  });

  describe("integration scenarios", () => {
    it("should handle complete flow setup workflow", () => {
      const { result } = renderHook(() => useFlowStore());

      // Set up basic flow page
      act(() => {
        result.current.setOnFlowPage(true);
        result.current.setPlaygroundPage(false);
      });

      // Configure positions
      act(() => {
        result.current.setPositionDictionary({ 100: 200 });
      });

      // Set up inputs/outputs
      act(() => {
        result.current.setInputs([{ name: "input1", type: "text" }]);
        result.current.setOutputs([{ name: "output1", type: "text" }]);
        result.current.setHasIO(true);
      });

      expect(result.current.onFlowPage).toBe(true);
      expect(result.current.playgroundPage).toBe(false);
      expect(result.current.positionDictionary).toEqual({ 100: 200 });
      expect(result.current.inputs).toHaveLength(1);
      expect(result.current.outputs).toHaveLength(1);
      expect(result.current.hasIO).toBe(true);
    });

    it("should handle state transitions correctly", () => {
      const { result } = renderHook(() => useFlowStore());

      // Start with playground
      act(() => {
        result.current.setPlaygroundPage(true);
        result.current.setOnFlowPage(false);
      });

      expect(result.current.playgroundPage).toBe(true);
      expect(result.current.onFlowPage).toBe(false);

      // Switch to flow page
      act(() => {
        result.current.setPlaygroundPage(false);
        result.current.setOnFlowPage(true);
      });

      expect(result.current.playgroundPage).toBe(false);
      expect(result.current.onFlowPage).toBe(true);
    });
  });

  describe("error handling and edge cases", () => {
    it("should handle empty position dictionary checks", () => {
      const { result } = renderHook(() => useFlowStore());

      // Should return true for any position when dictionary is empty
      expect(result.current.isPositionAvailable({ x: 100, y: 200 })).toBe(true);
    });

    it("should handle undefined/null values gracefully", () => {
      const { result } = renderHook(() => useFlowStore());

      act(() => {
        result.current.setInputs([]);
        result.current.setOutputs([]);
        result.current.setFlowPool({});
      });

      expect(result.current.inputs).toEqual([]);
      expect(result.current.outputs).toEqual([]);
      expect(result.current.flowPool).toEqual({});
    });

    it("should handle rapid state changes", () => {
      const { result } = renderHook(() => useFlowStore());

      act(() => {
        result.current.setPlaygroundPage(true);
        result.current.setPlaygroundPage(false);
        result.current.setOnFlowPage(true);
        result.current.setOnFlowPage(false);
        result.current.setHasIO(true);
        result.current.setHasIO(false);
      });

      expect(result.current.playgroundPage).toBe(false);
      expect(result.current.onFlowPage).toBe(false);
      expect(result.current.hasIO).toBe(false);
    });
  });

  describe("complex state management", () => {
    it("should maintain state consistency during concurrent operations", () => {
      const { result } = renderHook(() => useFlowStore());

      act(() => {
        // Simulate concurrent operations
        result.current.setPlaygroundPage(true);
        result.current.setPositionDictionary({ 10: 20, 30: 40 });
        result.current.setComponentsToUpdate([]);
        result.current.setInputs([{ name: "concurrent-input", type: "text" }]);
        result.current.setOutputs([
          { name: "concurrent-output", type: "text" },
        ]);
        result.current.setHasIO(true);
      });

      expect(result.current.playgroundPage).toBe(true);
      expect(result.current.positionDictionary).toEqual({ 10: 20, 30: 40 });
      expect(result.current.componentsToUpdate).toEqual([]);
      expect(result.current.inputs).toHaveLength(1);
      expect(result.current.outputs).toHaveLength(1);
      expect(result.current.hasIO).toBe(true);
    });
  });

  describe("componentsToUpdate staleness — setNode vs updateComponentsToUpdate", () => {
    const updatedCodeField = {
      type: "code",
      value: "new_code",
      required: false,
      list: false,
      show: false,
      readonly: true,
    };

    const outdatedEntry = {
      id: "node-1",
      icon: "icon-1",
      display_name: "Outdated Component",
      outdated: true,
      blocked: false,
      breakingChange: false,
      userEdited: false,
    };

    const updatedNode: AllNodeType = {
      id: "node-1",
      type: "genericNode",
      position: { x: 0, y: 0 },
      data: {
        id: "node-1",
        type: "UpdatedComponent",
        node: {
          display_name: "Updated Component",
          description: "",
          documentation: "",
          template: { code: updatedCodeField },
        },
      },
    } as AllNodeType;

    it("setNode should clear stale componentsToUpdate entries", () => {
      const { result } = renderHook(() => useFlowStore());

      act(() => {
        // Seed with a node and a stale componentsToUpdate entry
        useFlowStore.setState({
          nodes: [updatedNode],
          componentsToUpdate: [outdatedEntry],
        });
      });

      // Update the node via setNode (singular) — simulates useUpdateNodeCode path
      act(() => {
        result.current.setNode(
          "node-1",
          (old) =>
            ({
              ...old,
              data: {
                ...old.data,
                node: {
                  ...(old.data.node as Record<string, unknown>),
                  template: {
                    ...(((
                      old.data.node as { template?: Record<string, unknown> }
                    ).template ?? {}) as Record<string, unknown>),
                    code: { ...updatedCodeField },
                  },
                },
              },
            }) as unknown as AllNodeType,
        );
      });

      // setNode recalculates componentsToUpdate, so the updated node drops out of it
      expect(result.current.componentsToUpdate).toEqual([]);
    });

    it("updateComponentsToUpdate should clear entries when nodes are no longer outdated", () => {
      const { result } = renderHook(() => useFlowStore());
      const mockedCheckCodeValidity = checkCodeValidity as jest.Mock;

      act(() => {
        useFlowStore.setState({
          nodes: [updatedNode],
          componentsToUpdate: [outdatedEntry],
        });
      });

      // checkCodeValidity returns not-outdated for the updated node
      mockedCheckCodeValidity.mockReturnValue({
        outdated: false,
        blocked: false,
        breakingChange: false,
        userEdited: false,
      });

      act(() => {
        result.current.updateComponentsToUpdate(result.current.nodes);
      });

      expect(result.current.componentsToUpdate).toEqual([]);
    });

    it("updateComponentsToUpdate should re-populate entries when nodes are still outdated", () => {
      const { result } = renderHook(() => useFlowStore());
      const mockedCheckCodeValidity = checkCodeValidity as jest.Mock;

      act(() => {
        useFlowStore.setState({
          nodes: [updatedNode],
          componentsToUpdate: [],
        });
      });

      // checkCodeValidity returns outdated
      mockedCheckCodeValidity.mockReturnValue({
        outdated: true,
        blocked: false,
        breakingChange: false,
        userEdited: false,
      });

      act(() => {
        result.current.updateComponentsToUpdate(result.current.nodes);
      });

      expect(result.current.componentsToUpdate).toHaveLength(1);
      expect(result.current.componentsToUpdate[0].id).toBe("node-1");
      expect(result.current.componentsToUpdate[0].outdated).toBe(true);
    });

    it("updateComponentsToUpdate should populate blocked entries for unknown custom nodes", () => {
      const { result } = renderHook(() => useFlowStore());
      const mockedCheckCodeValidity = checkCodeValidity as jest.Mock;

      act(() => {
        useFlowStore.setState({
          nodes: [updatedNode],
          componentsToUpdate: [],
        });
      });

      mockedCheckCodeValidity.mockReturnValue({
        outdated: false,
        blocked: true,
        breakingChange: false,
        userEdited: false,
      });

      act(() => {
        result.current.updateComponentsToUpdate(result.current.nodes);
      });

      expect(result.current.componentsToUpdate).toHaveLength(1);
      expect(result.current.componentsToUpdate[0]).toMatchObject({
        id: "node-1",
        blocked: true,
        outdated: false,
      });
    });

    it("updateComponentsToUpdate should list a retired component whose code is current", () => {
      // Its code needs no update, but the editor still shows its retired bar.
      mockTemplates = retiredChromaTemplates;
      (checkCodeValidity as jest.Mock).mockImplementationOnce(
        realCheckCodeValidity,
      );

      act(() => {
        useFlowStore.getState().updateComponentsToUpdate([chromaNode("NEW")]);
      });

      expect(useFlowStore.getState().componentsToUpdate).toEqual([
        expect.objectContaining({
          id: "chroma-1",
          outdated: false,
          retired: true,
          retiredIn: "1.13.0",
          replacement: ["files_and_knowledge.Knowledge"],
        }),
      ]);
    });

    it("passes the custom-component policy and release retirement metadata into code validation", () => {
      const retirement = {
        retired_in: "1.13.0",
        replacement: ["files_and_knowledge.Knowledge"],
      };
      const { result } = renderHook(() => useFlowStore());
      const mockedCheckCodeValidity = checkCodeValidity as jest.Mock;

      mockedCheckCodeValidity.mockReturnValue({
        outdated: false,
        blocked: true,
        breakingChange: false,
        userEdited: false,
      });

      act(() => {
        useUtilityStore.setState({
          allowCustomComponents: false,
          retiredComponents: { [updatedNode.data.type]: retirement },
        });
        useFlowStore.setState({
          nodes: [updatedNode],
          componentsToUpdate: [],
        });
      });

      act(() => {
        result.current.updateComponentsToUpdate(result.current.nodes);
      });

      expect(mockedCheckCodeValidity).toHaveBeenCalledWith(
        updatedNode.data,
        {},
        false,
        new Set(),
        retirement,
      );
    });

    it.each([false, true])(
      "reports an outer Parser beside an inner group after import=%s",
      async (prepareImport) => {
        const { walkFlowNodes } = jest.requireActual<
          typeof import("@/utils/grouped-nodes")
        >("@/utils/grouped-nodes");
        const { processDataFromFlow, updateGroupRecursion } =
          jest.requireActual<typeof import("@/utils/reactflowUtils")>(
            "@/utils/reactflowUtils",
          );
        const flow = JSON.parse(
          JSON.stringify(
            jest.requireActual(
              "../../../../lfx/tests/data/component_compat/hard_flows/v1.13.0/nested_groups.json",
            ),
          ),
        ) as FlowType;
        const index = jest.requireActual<{
          entries: [string, Record<string, APIClassType>][];
        }>("../../../../lfx/src/lfx/_assets/component_index.json");
        mockTemplates = Object.assign(
          {},
          ...index.entries.map(([, components]) => components),
        );
        const parser = [
          ...walkFlowNodes(flow.data!.nodes, flow.data!.edges),
        ].find(
          ({ node }) =>
            node.type === "genericNode" && node.data.type === "ParserComponent",
        )?.node;
        if (!parser || parser.type !== "genericNode") {
          throw new Error("The historical nested group has no Parser");
        }
        parser.data.node!.outputs![0].method = "old_parse_method";
        if (prepareImport) {
          await processDataFromFlow(flow);
          for (const node of flow.data!.nodes) {
            updateGroupRecursion(node, flow.data!.edges, undefined, undefined);
          }
        }
        (checkCodeValidity as jest.Mock).mockImplementation(
          realCheckCodeValidity,
        );

        useFlowStore
          .getState()
          .updateComponentsToUpdate(flow.data!.nodes, flow.data!.edges);

        expect(useFlowStore.getState().componentsToUpdate).toEqual(
          expect.arrayContaining([
            expect.objectContaining({
              type: "ParserComponent",
              breakingChange: true,
            }),
            expect.objectContaining({ type: "URLComponent" }),
            expect.objectContaining({ type: "SplitText" }),
          ]),
        );
      },
    );

    it.each(["structured", "escaped", "legacy"])(
      "reports breaking nodes inside nested groups through %s proxy handles",
      (handleFormat) => {
        const leaf = {
          ...updatedNode,
          id: "parser-1",
          data: {
            ...updatedNode.data,
            id: "parser-1",
            type: "Parser",
            node: {
              ...updatedNode.data.node,
              outputs: [],
              template: {
                code: { ...updatedCodeField, value: "old_code" },
                input: {
                  type: "other",
                  input_types: ["Message", "Data"],
                  show: true,
                },
              },
            },
          },
        } as AllNodeType;
        const group = (id: string, child: AllNodeType, field: string) =>
          ({
            id,
            type: "genericNode",
            position: { x: 0, y: 0 },
            data: {
              id,
              type: "GroupNode",
              node: {
                template: {
                  input: { proxy: { id: child.id, field } },
                },
                flow: { data: { nodes: [child], edges: [] } },
              },
            },
          }) as unknown as AllNodeType;
        const outer = group("outer", group("inner", leaf, "input"), "input");
        const handle = {
          id: "outer",
          fieldName: "input",
          type: "other",
          proxy: { id: "inner", field: "input" },
        };
        const edge = {
          id: "incoming",
          source: "source",
          target: "outer",
          targetHandle:
            handleFormat === "legacy"
              ? "other|input|outer"
              : scapedJSONStringfy(handle),
          ...(handleFormat === "structured"
            ? { data: { targetHandle: handle } }
            : {}),
        } as EdgeType;
        mockTemplates = {
          Parser: {
            outputs: [],
            template: {
              code: updatedCodeField,
              input: {
                type: "other",
                input_types: ["Message"],
                show: true,
              },
            },
          },
        };
        (checkCodeValidity as jest.Mock).mockImplementation(
          jest.requireActual("@/CustomNodes/helpers/check-code-validity")
            .checkCodeValidity,
        );

        useFlowStore.getState().updateComponentsToUpdate([outer], [edge]);

        expect(useFlowStore.getState().componentsToUpdate).toEqual([
          expect.objectContaining({ id: "parser-1", breakingChange: true }),
        ]);

        useFlowStore.getState().updateComponentsToUpdate([outer], []);
        expect(useFlowStore.getState().componentsToUpdate).toEqual([
          expect.objectContaining({ id: "parser-1", breakingChange: false }),
        ]);
      },
    );

    it("recomputeComponentsToUpdateIfNeeded should skip recalculation when there are no nodes", () => {
      act(() => {
        useFlowStore.setState({
          nodes: [],
          componentsToUpdate: [outdatedEntry],
        });
      });

      recomputeComponentsToUpdateIfNeeded();

      expect(checkCodeValidity).not.toHaveBeenCalled();
      expect(useFlowStore.getState().componentsToUpdate).toEqual([
        outdatedEntry,
      ]);
    });

    it("recomputeComponentsToUpdateIfNeeded should recalculate when nodes exist", () => {
      const mockedCheckCodeValidity = checkCodeValidity as jest.Mock;
      mockedCheckCodeValidity.mockReturnValue({
        outdated: false,
        blocked: false,
        breakingChange: false,
        userEdited: false,
      });

      act(() => {
        useFlowStore.setState({
          nodes: [updatedNode],
          componentsToUpdate: [outdatedEntry],
        });
      });

      recomputeComponentsToUpdateIfNeeded();

      expect(mockedCheckCodeValidity).toHaveBeenCalledWith(
        updatedNode.data,
        {},
        true,
        new Set(),
        undefined,
      );
      expect(useFlowStore.getState().componentsToUpdate).toEqual([]);
    });
  });

  describe("breakingChange follows the edges and values a node has now", () => {
    // The current component changed the type of `inp` from str to int. The saved node's `inp` is
    // empty, so the update is breaking only when an edge goes into `inp` or `inp` holds a value.
    const output = {
      name: "out",
      display_name: "Out",
      types: ["Message"],
      method: "build",
      allows_loop: false,
    };
    const inp = (type: string, value: unknown) => ({
      type,
      value,
      show: true,
      required: false,
      list: false,
      readonly: false,
      input_types: ["Message"],
    });
    const savedNode = (value: unknown = ""): AllNodeType =>
      ({
        id: "target",
        type: "genericNode",
        position: { x: 0, y: 0 },
        data: {
          id: "target",
          type: "Retyped",
          node: {
            display_name: "Retyped",
            description: "",
            documentation: "",
            template: {
              code: { type: "code", value: "OLD" },
              inp: inp("str", value),
            },
            outputs: [output],
          },
        },
      }) as unknown as AllNodeType;
    const sourceNode = {
      id: "source",
      type: "genericNode",
      position: { x: 0, y: 0 },
      data: {
        id: "source",
        type: "Source",
        node: {
          display_name: "Source",
          description: "",
          documentation: "",
          template: {},
          outputs: [output],
        },
      },
    } as unknown as AllNodeType;
    const targetHandle = {
      fieldName: "inp",
      id: "target",
      inputTypes: ["Message"],
      type: "str",
    };
    const edgeIntoInp = {
      id: "edge-into-inp",
      source: "source",
      target: "target",
      targetHandle: scapedJSONStringfy(targetHandle),
      data: { targetHandle },
    } as unknown as EdgeType;

    const breakingChange = () =>
      useFlowStore
        .getState()
        .componentsToUpdate.find((component) => component.id === "target")
        ?.breakingChange;

    beforeEach(() => {
      (checkCodeValidity as jest.Mock).mockImplementation(
        jest.requireActual("@/CustomNodes/helpers/check-code-validity")
          .checkCodeValidity,
      );
      mockTemplates = {
        Retyped: {
          template: {
            code: { type: "code", value: "NEW" },
            inp: inp("int", 0),
          },
          outputs: [output],
        },
      };
    });

    afterEach(() => {
      (checkCodeValidity as jest.Mock).mockReset();
    });

    it("connecting an edge into the retyped field makes the update breaking", () => {
      act(() => {
        useFlowStore.getState().setNodes([sourceNode, savedNode()]);
      });
      expect(breakingChange()).toBe(false);

      act(() => {
        useFlowStore.getState().setEdges([edgeIntoInp]);
      });
      expect(breakingChange()).toBe(true);
    });

    it("requires review for a live edge with incomplete cached handle metadata", () => {
      const edge = {
        ...edgeIntoInp,
        data: { targetHandle: {} },
      } as EdgeType;
      act(() => {
        useFlowStore
          .getState()
          .setNodesAndEdges([sourceNode, savedNode()], [edge]);
      });

      expect(useFlowStore.getState().edges).toHaveLength(1);
      expect(breakingChange()).toBe(true);
    });

    it("deleting the edge makes the update safe again", () => {
      act(() => {
        useFlowStore
          .getState()
          .setNodesAndEdges([sourceNode, savedNode()], [edgeIntoInp]);
      });
      expect(breakingChange()).toBe(true);

      act(() => {
        useFlowStore.getState().deleteEdge(edgeIntoInp.id);
      });
      expect(breakingChange()).toBe(false);
    });

    it("removing the edge through onEdgesChange makes the update safe again", () => {
      (applyEdgeChanges as jest.Mock).mockImplementationOnce(
        jest.requireActual("@xyflow/react").applyEdgeChanges,
      );
      act(() => {
        useFlowStore
          .getState()
          .setNodesAndEdges([sourceNode, savedNode()], [edgeIntoInp]);
      });
      expect(breakingChange()).toBe(true);

      act(() => {
        useFlowStore
          .getState()
          .onEdgesChange([{ id: edgeIntoInp.id, type: "remove" }]);
      });
      expect(useFlowStore.getState().edges).toEqual([]);
      expect(breakingChange()).toBe(false);
    });

    it("selecting an edge keeps componentsToUpdate, and removing it still recomputes", () => {
      const realApplyEdgeChanges =
        jest.requireActual("@xyflow/react").applyEdgeChanges;
      (applyEdgeChanges as jest.Mock)
        .mockImplementationOnce(realApplyEdgeChanges)
        .mockImplementationOnce(realApplyEdgeChanges);
      act(() => {
        useFlowStore
          .getState()
          .setNodesAndEdges([sourceNode, savedNode()], [edgeIntoInp]);
      });
      const before = useFlowStore.getState().componentsToUpdate;
      expect(breakingChange()).toBe(true);

      act(() => {
        useFlowStore
          .getState()
          .onEdgesChange([
            { id: edgeIntoInp.id, type: "select", selected: true },
          ]);
      });
      expect(useFlowStore.getState().edges[0].selected).toBe(true);
      expect(useFlowStore.getState().componentsToUpdate).toBe(before);

      act(() => {
        useFlowStore
          .getState()
          .onEdgesChange([{ id: edgeIntoInp.id, type: "remove" }]);
      });
      expect(breakingChange()).toBe(false);
    });

    it("typing a value into the retyped field makes the update breaking", () => {
      act(() => {
        useFlowStore.getState().setNodes([sourceNode, savedNode()]);
      });
      expect(breakingChange()).toBe(false);

      act(() => {
        useFlowStore.getState().setNode("target", savedNode("hello"));
      });
      expect(breakingChange()).toBe(true);
    });

    it("setNodes then setEdges, as undo and paste do, ends with the edges counted", () => {
      act(() => {
        useFlowStore.getState().setNodes([sourceNode, savedNode()]);
        useFlowStore.getState().setEdges([edgeIntoInp]);
      });

      expect(breakingChange()).toBe(true);
    });
  });

  describe("pending node update tracking — registerNodeUpdate / completeNodeUpdate / waitForNodeUpdates", () => {
    it("waitForNodeUpdates resolves immediately when no updates are pending", async () => {
      await expect(waitForNodeUpdates()).resolves.toBeUndefined();
    });

    it("waitForNodeUpdates waits until completeNodeUpdate is called", async () => {
      registerNodeUpdate("n1");

      let resolved = false;
      const p = waitForNodeUpdates().then(() => {
        resolved = true;
      });

      // Should still be waiting
      await Promise.resolve(); // flush microtasks
      expect(resolved).toBe(false);

      completeNodeUpdate("n1");
      await p;
      expect(resolved).toBe(true);
    });

    it("waitForNodeUpdates waits for multiple pending updates", async () => {
      registerNodeUpdate("a");
      registerNodeUpdate("b");

      let resolved = false;
      const p = waitForNodeUpdates().then(() => {
        resolved = true;
      });

      completeNodeUpdate("a");
      await Promise.resolve();
      expect(resolved).toBe(false);

      completeNodeUpdate("b");
      await p;
      expect(resolved).toBe(true);
    });

    it("waitForNodeUpdates times out if updates never complete", async () => {
      registerNodeUpdate("stuck");

      const start = Date.now();
      await waitForNodeUpdates(200); // short timeout for test
      const elapsed = Date.now() - start;

      expect(elapsed).toBeGreaterThanOrEqual(150);
      // Clean up
      completeNodeUpdate("stuck");
    });

    it("duplicate registerNodeUpdate for same ID is a no-op", async () => {
      registerNodeUpdate("x");
      registerNodeUpdate("x"); // should not replace the first

      let resolved = false;
      const p = waitForNodeUpdates().then(() => {
        resolved = true;
      });

      completeNodeUpdate("x");
      await p;
      expect(resolved).toBe(true);
    });
  });

  describe("clearAndSetEdgesRunning", () => {
    const createEdge = (
      id: string,
      sourceHandleId: string,
      overrides: Partial<EdgeType> = {},
    ): EdgeType =>
      ({
        id,
        source: `src-${id}`,
        target: `tgt-${id}`,
        animated: false,
        className: "",
        data: { sourceHandle: { id: sourceHandleId } },
        ...overrides,
      }) as unknown as EdgeType;

    it("should clear all edge animations when no nextIds provided", () => {
      const { result } = renderHook(() => useFlowStore());

      act(() => {
        useFlowStore.setState({
          edges: [
            createEdge("e1", "n1", { animated: true, className: "running" }),
            createEdge("e2", "n2", { animated: true, className: "running" }),
          ],
        });
      });

      act(() => {
        result.current.clearAndSetEdgesRunning();
      });

      expect(result.current.edges.every((e) => !e.animated)).toBe(true);
      expect(result.current.edges.every((e) => e.className === "")).toBe(true);
    });

    it("should set matching edges to animated/running when nextIds provided", () => {
      const { result } = renderHook(() => useFlowStore());

      act(() => {
        useFlowStore.setState({
          edges: [
            createEdge("e1", "n1"),
            createEdge("e2", "n2"),
            createEdge("e3", "n3"),
          ],
          stopNodeId: undefined,
        });
      });

      act(() => {
        result.current.clearAndSetEdgesRunning(["n1", "n3"]);
      });

      const edges = result.current.edges;
      expect(edges[0].animated).toBe(true);
      expect(edges[0].className).toBe("running");
      expect(edges[1].animated).toBe(false);
      expect(edges[1].className).toBe("");
      expect(edges[2].animated).toBe(true);
      expect(edges[2].className).toBe("running");
    });

    it("should not animate edges matching stopNodeId", () => {
      const { result } = renderHook(() => useFlowStore());

      act(() => {
        useFlowStore.setState({
          edges: [createEdge("e1", "n1"), createEdge("e2", "n2")],
          stopNodeId: "n1",
        });
      });

      act(() => {
        result.current.clearAndSetEdgesRunning(["n1", "n2"]);
      });

      const edges = result.current.edges;
      expect(edges[0].animated).toBe(false);
      expect(edges[0].className).toBe("");
      expect(edges[1].animated).toBe(true);
      expect(edges[1].className).toBe("running");
    });

    it("should handle empty edges array", () => {
      const { result } = renderHook(() => useFlowStore());

      act(() => {
        useFlowStore.setState({ edges: [] });
      });

      act(() => {
        result.current.clearAndSetEdgesRunning(["n1"]);
      });

      expect(result.current.edges).toEqual([]);
    });

    it("should create new edge objects (immutability check)", () => {
      const { result } = renderHook(() => useFlowStore());
      const originalEdge = createEdge("e1", "n1");

      act(() => {
        useFlowStore.setState({ edges: [originalEdge], stopNodeId: undefined });
      });

      const edgeBefore = result.current.edges[0];

      act(() => {
        result.current.clearAndSetEdgesRunning(["n1"]);
      });

      const edgeAfter = result.current.edges[0];
      expect(edgeAfter).not.toBe(edgeBefore);
      expect(edgeAfter.animated).toBe(true);
    });
  });

  describe("addDataToFlowPool", () => {
    const mockVertexData = {
      id: "node-1",
      data: { results: {} },
      valid: true,
    } as unknown as VertexBuildTypeAPI;

    const mockVertexData2 = {
      id: "node-1",
      data: { results: { other: true } },
      valid: true,
    } as unknown as VertexBuildTypeAPI;

    it("should add data to new nodeId entry", () => {
      const { result } = renderHook(() => useFlowStore());

      act(() => {
        result.current.addDataToFlowPool(mockVertexData, "node-1");
      });

      expect(result.current.flowPool["node-1"]).toEqual([mockVertexData]);
    });

    it("should append data to existing nodeId entry", () => {
      const { result } = renderHook(() => useFlowStore());

      act(() => {
        result.current.addDataToFlowPool(mockVertexData, "node-1");
      });

      act(() => {
        result.current.addDataToFlowPool(mockVertexData2, "node-1");
      });

      expect(result.current.flowPool["node-1"]).toHaveLength(2);
      expect(result.current.flowPool["node-1"][0]).toEqual(mockVertexData);
      expect(result.current.flowPool["node-1"][1]).toEqual(mockVertexData2);
    });

    it("should not mutate previous flowPool reference", () => {
      const { result } = renderHook(() => useFlowStore());

      act(() => {
        result.current.addDataToFlowPool(mockVertexData, "node-1");
      });

      const poolAfterFirst = result.current.flowPool;

      act(() => {
        result.current.addDataToFlowPool(mockVertexData2, "node-1");
      });

      const poolAfterSecond = result.current.flowPool;
      expect(poolAfterSecond).not.toBe(poolAfterFirst);
    });
  });

  describe("appendLogToFlowPool", () => {
    const mockLog = {
      name: "Test Log",
      message: "hello",
      type: "info",
    } as unknown as LogsLogType;
    const mockLog2 = {
      name: "Second Log",
      message: "world",
      type: "info",
    } as unknown as LogsLogType;

    it("creates a new pool entry with the log when no entry exists for nodeId", () => {
      const { result } = renderHook(() => useFlowStore());

      act(() => {
        result.current.appendLogToFlowPool(
          "node-99",
          "component_as_tool",
          mockLog,
        );
      });

      const entry = result.current.flowPool["node-99"];
      expect(entry).toHaveLength(1);
      expect(entry[0].data.logs["component_as_tool"]).toEqual([mockLog]);
    });

    it("appends a log to the latest existing entry for nodeId", () => {
      const { result } = renderHook(() => useFlowStore());

      act(() => {
        result.current.appendLogToFlowPool(
          "node-99",
          "component_as_tool",
          mockLog,
        );
      });
      act(() => {
        result.current.appendLogToFlowPool(
          "node-99",
          "component_as_tool",
          mockLog2,
        );
      });

      const logs =
        result.current.flowPool["node-99"].at(-1)!.data.logs[
          "component_as_tool"
        ];
      expect(logs).toEqual([mockLog, mockLog2]);
    });

    it("does not overwrite logs for a different output key on the same node", () => {
      const { result } = renderHook(() => useFlowStore());

      act(() => {
        result.current.appendLogToFlowPool("node-99", "output_a", mockLog);
      });
      act(() => {
        result.current.appendLogToFlowPool("node-99", "output_b", mockLog2);
      });

      const latest = result.current.flowPool["node-99"].at(-1)!.data.logs;
      expect(latest["output_a"]).toEqual([mockLog]);
      expect(latest["output_b"]).toEqual([mockLog2]);
    });
  });

  describe("buildFlow analytics — trackFlowBuild integration", () => {
    let mockedRunFlow: jest.Mock;
    let trackFlowBuildMock: jest.Mock;

    beforeAll(() => {
      // Cast through unknown so the test does not depend on the bridge module's
      // public type — we only care about controlling the side effect.
      const bridge = jest.requireMock(
        "@/controllers/API/agui/run-flow-bridge",
      ) as { runFlowAGUI: jest.Mock };
      mockedRunFlow = bridge.runFlowAGUI;

      const analytics = jest.requireMock("@/customization/utils/analytics") as {
        trackFlowBuild: jest.Mock;
      };
      trackFlowBuildMock = analytics.trackFlowBuild;

      // Make `currentFlow` resolvable inside buildFlow.
      const flowsManager = jest.requireMock("../flowsManagerStore") as {
        default: {
          __setCurrentFlow: (
            flow: { id: string; name: string } | undefined,
          ) => void;
        };
      };
      flowsManager.default.__setCurrentFlow({
        id: "flow-abc",
        name: "Test Flow",
      });
    });

    beforeEach(() => {
      mockedRunFlow.mockReset();
      trackFlowBuildMock.mockReset();
      useAuthStore.setState({
        isAuthenticated: false,
        autoLogin: null,
        userData: null,
      });
      useUtilityStore.setState({ clientId: "" });
      act(() => {
        useFlowStore.setState({
          nodes: [],
          edges: [],
          buildInfo: null,
          flowBuildStatus: {},
          isBuilding: false,
          componentsToUpdate: [],
        });
      });
    });

    it("does not run a flow the server has moved past", async () => {
      mockCheckFlowVersion.mockResolvedValueOnce({ outcome: "conflict" });
      mockSetNoticeData.mockClear();

      await useFlowStore.getState().buildFlow({});

      expect(mockCheckFlowVersion).toHaveBeenCalledWith("flow-abc", null);
      expect(mockedRunFlow).not.toHaveBeenCalled();
      expect(mockSetNoticeData).toHaveBeenCalledWith({
        title: "multiEdit.notice.runBlocked",
      });
    });

    it("fires trackFlowBuild with isError=false after a successful run", async () => {
      mockedRunFlow.mockImplementation(async () => {
        // The bridge writes success into the store on `RUN_FINISHED`.
        useFlowStore.setState({ buildInfo: { success: true } });
      });

      await useFlowStore.getState().buildFlow({});

      expect(mockedRunFlow).toHaveBeenCalledTimes(1);
      expect(trackFlowBuildMock).toHaveBeenCalledWith("Test Flow", false, {
        flowId: "flow-abc",
      });
    });

    it("runs a drifted built-in when server-side substitution is enabled", async () => {
      useUtilityStore.setState({
        allowCustomComponents: false,
        substituteOutdatedComponentCode: true,
      });
      (checkCodeValidity as jest.Mock).mockReturnValueOnce({
        outdated: true,
        blocked: false,
        breakingChange: false,
        userEdited: false,
      });
      useFlowStore.setState({ nodes: [mockNode] });
      mockedRunFlow.mockResolvedValue(undefined);

      await useFlowStore.getState().buildFlow({});

      expect(mockedRunFlow).toHaveBeenCalledTimes(1);
      expect(useFlowStore.getState().componentsToUpdate).toEqual([
        expect.objectContaining({ outdated: true, blocked: false }),
      ]);
    });

    it("keeps blocking drifted built-ins when server-side substitution is disabled", async () => {
      useUtilityStore.setState({
        allowCustomComponents: false,
        substituteOutdatedComponentCode: false,
      });
      (checkCodeValidity as jest.Mock).mockReturnValueOnce({
        outdated: true,
        blocked: false,
        breakingChange: false,
        userEdited: false,
      });
      useFlowStore.setState({ nodes: [mockNode] });

      await expect(useFlowStore.getState().buildFlow({})).rejects.toThrow(
        "Outdated components must be updated",
      );
      expect(mockedRunFlow).not.toHaveBeenCalled();
    });

    // A retired component fails when the flow runs in every mode, so it blocks
    // the run whether or not its code is current. An edited one is blocked too:
    // an edit usually keeps the retired imports or base class.
    it.each([
      [false, false, "OLD", false],
      [false, false, "NEW", false],
      [false, true, "OLD", false],
      [false, true, "NEW", false],
      [true, false, "OLD", false],
      [true, false, "NEW", false],
      [true, true, "OLD", false],
      [true, true, "NEW", false],
      [false, false, "OLD", true],
      [false, false, "NEW", true],
      [false, true, "OLD", true],
      [false, true, "NEW", true],
      [true, false, "OLD", true],
      [true, false, "NEW", true],
      [true, true, "OLD", true],
      [true, true, "NEW", true],
    ])(
      "names a retired component and its replacement instead of running it (custom components allowed: %s, substitution: %s, code: %s, edited: %s)",
      async (
        allowCustomComponents,
        substituteOutdatedComponentCode,
        code,
        edited,
      ) => {
        useUtilityStore.setState({
          allowCustomComponents,
          substituteOutdatedComponentCode,
        });
        mockTemplates = retiredChromaTemplates;
        (checkCodeValidity as jest.Mock).mockImplementationOnce(
          realCheckCodeValidity,
        );
        useFlowStore.setState({ nodes: [chromaNode(code, edited)] });

        await expect(useFlowStore.getState().buildFlow({})).rejects.toThrow(
          "Retired components must be replaced",
        );
        expect(mockSetErrorData).toHaveBeenCalledWith({
          title: "Retired components must be replaced before building",
          list: [
            "Chroma DB was retired in 1.13.0 and fails when the flow runs. Use Knowledge.",
          ],
        });
        expect(mockedRunFlow).not.toHaveBeenCalled();
      },
    );

    it.each([true, false])(
      "translates the retirement alert with replacement available %s",
      async (hasReplacement) => {
        await i18n.changeLanguage("fr");
        mockTemplates = {
          ...retiredChromaTemplates,
          Chroma: {
            ...retiredChromaTemplates.Chroma,
            replacement: hasReplacement
              ? retiredChromaTemplates.Chroma.replacement
              : [],
          },
        };
        (checkCodeValidity as jest.Mock).mockImplementationOnce(
          realCheckCodeValidity,
        );
        useFlowStore.setState({ nodes: [chromaNode("NEW")] });

        await expect(useFlowStore.getState().buildFlow({})).rejects.toThrow(
          fr["errors.retiredComponents"],
        );

        const message = hasReplacement
          ? fr["errors.retiredComponentWithReplacement"]
          : fr["errors.retiredComponentWithoutReplacement"];
        expect(mockSetErrorData).toHaveBeenCalledWith({
          title: fr["errors.retiredComponentsBeforeBuilding"],
          list: [
            message
              .replace("{{component}}", "Chroma DB")
              .replace("{{version}}", "1.13.0")
              .replace("{{replacement}}", "Knowledge"),
          ],
        });
        expect(mockedRunFlow).not.toHaveBeenCalled();
      },
    );

    it("names a retired component in the missing-fields alert", async () => {
      mockTemplates = retiredChromaTemplates;
      (checkCodeValidity as jest.Mock).mockImplementationOnce(
        realCheckCodeValidity,
      );
      mockValidateNodes.mockReturnValueOnce([
        { id: "chroma-1", errors: ["Chroma DB is missing Collection Name."] },
      ]);
      useFlowStore.setState({
        nodes: [chromaNode("NEW")],
        componentsToUpdate: [],
      });

      await expect(useFlowStore.getState().buildFlow({})).rejects.toThrow(
        "Invalid components",
      );
      expect(mockSetErrorData).toHaveBeenCalledTimes(1);
      expect(mockSetErrorData).toHaveBeenCalledWith({
        title: expect.any(String),
        list: [
          "Chroma DB is missing Collection Name.",
          "Chroma DB was retired in 1.13.0 and fails when the flow runs. Use Knowledge.",
        ],
      });
      expect(mockedRunFlow).not.toHaveBeenCalled();
    });

    it("blocks a run when a component was disabled by an administrator", async () => {
      // The catalog drops a blocked component from /all, so its node loses its
      // template. That used to be ignored unless custom components were off,
      // leaving the run to fail server side with a generic error.
      mockTemplates = { SomeKnownType: {} };
      useUtilityStore.setState({
        allowCustomComponents: true,
        substituteOutdatedComponentCode: true,
        blockedComponentTypes: new Set(["TestComponent"]),
      });
      (checkCodeValidity as jest.Mock).mockReturnValueOnce({
        outdated: false,
        blocked: true,
        breakingChange: false,
        userEdited: false,
      });
      useFlowStore.setState({ nodes: [mockNode] });

      await expect(useFlowStore.getState().buildFlow({})).rejects.toThrow(
        "Components disabled by an administrator must be removed before building",
      );
      expect(mockedRunFlow).not.toHaveBeenCalled();
    });

    describe("partial builds", () => {
      // A partial build only executes the requested subgraph, so a blocked node
      // outside it has nothing to do with the run and must not reject it.
      const blockedNode = {
        id: "node-blocked",
        type: "genericNode",
        position: { x: 0, y: 0 },
        data: {
          id: "node-blocked",
          type: "BlockedComponent",
          node: { display_name: "Blocked Node" },
        },
      } as unknown as AllNodeType;
      const healthyNode = {
        id: "node-healthy",
        type: "genericNode",
        position: { x: 200, y: 0 },
        data: { id: "node-healthy", node: { display_name: "Healthy Node" } },
      } as unknown as AllNodeType;
      const edgeBlockedToHealthy = {
        id: "edge-blocked-healthy",
        source: "node-blocked",
        target: "node-healthy",
      } as EdgeType;

      const validityByNodeId = (nodeId: string) => ({
        outdated: false,
        blocked: nodeId === "node-blocked",
        breakingChange: false,
        userEdited: false,
      });

      beforeEach(() => {
        mockTemplates = { SomeKnownType: {} };
        useUtilityStore.setState({
          allowCustomComponents: true,
          substituteOutdatedComponentCode: true,
          blockedComponentTypes: new Set(["BlockedComponent"]),
        });
        (checkCodeValidity as jest.Mock).mockImplementation(
          (data: { id: string }) => validityByNodeId(data.id),
        );
        mockedRunFlow.mockResolvedValue(undefined);
      });

      it("runs a downstream build that starts after the blocked component", async () => {
        useFlowStore.setState({
          nodes: [blockedNode, healthyNode],
          edges: [edgeBlockedToHealthy],
        });

        await useFlowStore
          .getState()
          .buildFlow({ startNodeId: "node-healthy" });

        expect(mockedRunFlow).toHaveBeenCalledTimes(1);
        // The banner still reports the blocked node: only the preflight is scoped.
        expect(useFlowStore.getState().componentsToUpdate).toEqual([
          expect.objectContaining({ id: "node-blocked", blocked: true }),
        ]);
      });

      it.each([true, false])(
        "checks blocked children only when their group is in the build (included=%s)",
        async (included) => {
          const group = {
            id: "group",
            type: "genericNode",
            position: { x: 0, y: 0 },
            data: {
              id: "group",
              type: "GroupNode",
              node: {
                template: {},
                flow: { data: { nodes: [blockedNode], edges: [] } },
              },
            },
          } as unknown as AllNodeType;
          useFlowStore.setState({
            nodes: [group, healthyNode],
            edges: [{ ...edgeBlockedToHealthy, source: "group" }],
          });

          const build = useFlowStore
            .getState()
            .buildFlow({ startNodeId: included ? "group" : "node-healthy" });

          if (included) {
            await expect(build).rejects.toThrow(
              "Components disabled by an administrator must be removed before building",
            );
            expect(mockedRunFlow).not.toHaveBeenCalled();
          } else {
            await build;
            expect(mockedRunFlow).toHaveBeenCalled();
          }
        },
      );

      it("runs an upstream build that stops before the blocked component", async () => {
        useFlowStore.setState({
          nodes: [healthyNode, blockedNode],
          edges: [
            {
              id: "edge-healthy-blocked",
              source: "node-healthy",
              target: "node-blocked",
            } as EdgeType,
          ],
        });

        await useFlowStore.getState().buildFlow({ stopNodeId: "node-healthy" });

        expect(mockedRunFlow).toHaveBeenCalledTimes(1);
      });

      it("blocks a downstream build that reaches the blocked component", async () => {
        useFlowStore.setState({
          nodes: [blockedNode, healthyNode],
          edges: [edgeBlockedToHealthy],
        });

        await expect(
          useFlowStore.getState().buildFlow({ startNodeId: "node-blocked" }),
        ).rejects.toThrow(
          "Components disabled by an administrator must be removed before building",
        );
        expect(mockedRunFlow).not.toHaveBeenCalled();
      });

      it("blocks an upstream build that reaches the blocked component", async () => {
        useFlowStore.setState({
          nodes: [blockedNode, healthyNode],
          edges: [edgeBlockedToHealthy],
        });

        await expect(
          useFlowStore.getState().buildFlow({ stopNodeId: "node-healthy" }),
        ).rejects.toThrow(
          "Components disabled by an administrator must be removed before building",
        );
        expect(mockedRunFlow).not.toHaveBeenCalled();
      });
    });

    it("still runs an outdated component while custom components are allowed", async () => {
      // Only a missing template is newly enforced; drift keeps its old behavior.
      useUtilityStore.setState({
        allowCustomComponents: true,
        substituteOutdatedComponentCode: false,
      });
      (checkCodeValidity as jest.Mock).mockReturnValueOnce({
        outdated: true,
        blocked: false,
        breakingChange: false,
        userEdited: false,
      });
      useFlowStore.setState({ nodes: [mockNode] });

      await useFlowStore.getState().buildFlow({});

      expect(mockedRunFlow).toHaveBeenCalledTimes(1);
    });

    it("keeps blocking unknown components when server-side substitution is enabled", async () => {
      useUtilityStore.setState({
        allowCustomComponents: false,
        substituteOutdatedComponentCode: true,
      });
      (checkCodeValidity as jest.Mock).mockReturnValueOnce({
        outdated: false,
        blocked: true,
        breakingChange: false,
        userEdited: false,
      });
      useFlowStore.setState({ nodes: [mockNode] });

      await expect(useFlowStore.getState().buildFlow({})).rejects.toThrow(
        "Custom components are blocked while custom components are disabled",
      );
      expect(mockedRunFlow).not.toHaveBeenCalled();
    });

    it("builds a component the policy does not name", async () => {
      // LE-2226: a policy blocking some other component — or only a starter
      // template — must not stop this run. A missing template is equally an
      // uninstalled bundle, an imported flow, or the user's own component.
      mockTemplates = { SomeKnownType: {} };
      useUtilityStore.setState({
        allowCustomComponents: true,
        substituteOutdatedComponentCode: true,
        blockedComponentTypes: new Set(["SomeOtherComponent"]),
      });
      (checkCodeValidity as jest.Mock).mockReturnValueOnce({
        outdated: false,
        blocked: true,
        breakingChange: false,
        userEdited: false,
      });
      useFlowStore.setState({ nodes: [mockNode] });
      mockedRunFlow.mockResolvedValue(undefined);

      await useFlowStore.getState().buildFlow({});

      expect(mockedRunFlow).toHaveBeenCalledTimes(1);
    });

    it("builds a user-authored component when no policy is in force", async () => {
      // A component someone wrote themselves carries code and has no registry
      // template, which is indistinguishable from a policy-blocked one. With
      // custom components allowed and no policy set it is legitimate, so
      // rejecting the build would stop people running their own work.
      mockTemplates = { SomeKnownType: {} };
      useUtilityStore.setState({
        allowCustomComponents: true,
        substituteOutdatedComponentCode: true,
        blockedComponentTypes: new Set<string>(),
      });
      (checkCodeValidity as jest.Mock).mockReturnValueOnce({
        outdated: false,
        blocked: true,
        breakingChange: false,
        userEdited: false,
      });
      useFlowStore.setState({ nodes: [mockNode] });
      mockedRunFlow.mockResolvedValue(undefined);

      await useFlowStore.getState().buildFlow({});

      expect(mockedRunFlow).toHaveBeenCalledTimes(1);
    });

    it("delegates component policy to the backend on a cold public Playground", async () => {
      const { checkCodeValidity: realCheckCodeValidity } = jest.requireActual(
        "@/CustomNodes/helpers/check-code-validity",
      ) as typeof import("@/CustomNodes/helpers/check-code-validity");
      useUtilityStore.setState({
        allowCustomComponents: false,
        substituteOutdatedComponentCode: false,
      });
      (checkCodeValidity as jest.Mock).mockImplementationOnce(
        realCheckCodeValidity,
      );
      const codeBearingNode = {
        ...mockNode,
        data: {
          ...mockNode.data,
          type: "ChatInput",
          node: {
            ...mockNode.data.node,
            template: { code: { value: "# stored ChatInput code" } },
          },
        },
      } as AllNodeType;
      useFlowStore.setState({
        nodes: [codeBearingNode],
        playgroundPage: true,
      });
      mockedRunFlow.mockResolvedValue(undefined);

      await useFlowStore.getState().buildFlow({});

      expect(useFlowStore.getState().componentsToUpdate).toEqual([
        expect.objectContaining({ blocked: true, outdated: false }),
      ]);
      expect(mockedRunFlow).toHaveBeenCalledTimes(1);
    });

    it("fires trackFlowBuild with isError=true and the error list after a failure", async () => {
      const errorList = ["boom"];
      mockedRunFlow.mockImplementation(async () => {
        useFlowStore.setState({
          buildInfo: { success: false, error: errorList },
        });
      });

      await useFlowStore.getState().buildFlow({});

      expect(mockedRunFlow).toHaveBeenCalledTimes(1);
      expect(trackFlowBuildMock).toHaveBeenCalledWith("Test Flow", true, {
        flowId: "flow-abc",
        error: errorList,
      });
    });

    it("passes silent and sets the active building session before the AG-UI run", async () => {
      mockedRunFlow.mockImplementation(async () => {
        const state = useFlowStore.getState();
        expect(state.buildingFlowId).toBe("flow-abc");
        expect(state.buildingSessionId).toBe("session-123");
        useFlowStore.setState({ buildInfo: null });
      });

      await useFlowStore.getState().buildFlow({
        silent: true,
        session: "session-123",
      });

      expect(mockedRunFlow).toHaveBeenCalledWith(
        expect.objectContaining({
          flowId: "flow-abc",
          threadId: "session-123",
          silent: true,
        }),
      );
      expect(trackFlowBuildMock).toHaveBeenCalledWith("Test Flow", false, {
        flowId: "flow-abc",
      });
    });

    it("uses the public playground virtual flow id for the active building session", async () => {
      const expectedFlowId = uuidv5("client:client-123_flow-abc", uuidv5.DNS);

      useUtilityStore.setState({ clientId: "client-123" });
      useAuthStore.setState({
        isAuthenticated: false,
        autoLogin: true,
        userData: null,
      });
      useFlowStore.setState({ playgroundPage: true });
      mockedRunFlow.mockImplementation(async () => {
        const state = useFlowStore.getState();
        expect(state.buildingFlowId).toBe(expectedFlowId);
        expect(state.buildingSessionId).toBe("session-123");
        useFlowStore.setState({ buildInfo: null });
      });

      await useFlowStore.getState().buildFlow({
        session: "session-123",
      });

      expect(mockedRunFlow).toHaveBeenCalledWith(
        expect.objectContaining({
          flowId: "flow-abc",
          threadId: "session-123",
        }),
      );
    });

    it("uses the authenticated user virtual flow id for the active building session", async () => {
      const expectedFlowId = uuidv5("user:user-123_flow-abc", uuidv5.DNS);

      useAuthStore.setState({
        isAuthenticated: true,
        autoLogin: false,
        userData: { id: "user-123" },
      });
      useFlowStore.setState({ playgroundPage: true });
      mockedRunFlow.mockImplementation(async () => {
        const state = useFlowStore.getState();
        expect(state.buildingFlowId).toBe(expectedFlowId);
        expect(state.buildingSessionId).toBe("session-123");
        useFlowStore.setState({ buildInfo: null });
      });

      await useFlowStore.getState().buildFlow({
        session: "session-123",
      });

      expect(mockedRunFlow).toHaveBeenCalledWith(
        expect.objectContaining({
          flowId: "flow-abc",
          threadId: "session-123",
        }),
      );
    });

    describe("stopBuilding during node updates", () => {
      const createDeferred = <T = void>() => {
        let resolve!: (value: T | PromiseLike<T>) => void;
        let reject!: (reason?: unknown) => void;
        const promise = new Promise<T>((res, rej) => {
          resolve = res;
          reject = rej;
        });
        return { promise, resolve, reject };
      };

      beforeEach(() => {
        act(() => {
          useFlowStore.setState({ buildController: new AbortController() });
        });
      });

      it("aborts the pending build when stopBuilding is called while waiting for node updates", async () => {
        registerNodeUpdate("updating-node");
        try {
          const buildPromise = useFlowStore.getState().buildFlow({});

          await waitFor(() => {
            expect(useFlowStore.getState().isBuilding).toBe(true);
          });

          act(() => {
            useFlowStore.getState().stopBuilding();
          });

          expect(useFlowStore.getState().isBuilding).toBe(false);

          completeNodeUpdate("updating-node");
          await buildPromise;

          expect(mockedRunFlow).not.toHaveBeenCalled();
          expect(useFlowStore.getState().isBuilding).toBe(false);
        } finally {
          completeNodeUpdate("updating-node");
        }
      });

      it("keeps an active valid build's controller intact when an overlapping build fails synchronous validation", async () => {
        const check1 = createDeferred<{ outcome: string }>();
        const check2 = createDeferred<{ outcome: string }>();
        const runDeferred = createDeferred<void>();
        let activeSignal: AbortSignal | undefined;

        mockCheckFlowVersion
          .mockReturnValueOnce(check1.promise)
          .mockReturnValueOnce(check2.promise);
        mockedRunFlow.mockImplementationOnce(
          async ({ signal }: { signal?: AbortSignal }) => {
            activeSignal = signal;
            await runDeferred.promise;
          },
        );

        const build1 = useFlowStore.getState().buildFlow({});
        const build2 = useFlowStore.getState().buildFlow({});

        try {
          check1.resolve({ outcome: "current" });
          await waitFor(() => {
            expect(mockedRunFlow).toHaveBeenCalledTimes(1);
          });
          expect(activeSignal).toBeDefined();
          expect(activeSignal?.aborted).toBe(false);

          mockValidateNodes.mockReturnValueOnce([
            { id: "node-1", errors: ["Missing required field"] },
          ]);
          check2.resolve({ outcome: "current" });

          await expect(build2).rejects.toThrow("Invalid components");
          expect(activeSignal?.aborted).toBe(false);

          act(() => {
            useFlowStore.getState().stopBuilding();
          });

          expect(activeSignal?.aborted).toBe(true);
        } finally {
          runDeferred.resolve();
          await build1;
        }
      });

      it("aborts both builds when stopBuilding is called during overlapping node-update waits", async () => {
        const check1 = createDeferred<{ outcome: string }>();
        const check2 = createDeferred<{ outcome: string }>();
        mockCheckFlowVersion
          .mockReturnValueOnce(check1.promise)
          .mockReturnValueOnce(check2.promise);

        registerNodeUpdate("updating-node");
        try {
          const build1 = useFlowStore.getState().buildFlow({});
          const build2 = useFlowStore.getState().buildFlow({});

          check1.resolve({ outcome: "current" });
          await waitFor(() => {
            expect(useFlowStore.getState().isBuilding).toBe(true);
          });
          const controller1 = useFlowStore.getState().buildController;

          check2.resolve({ outcome: "current" });
          await waitFor(() => {
            expect(useFlowStore.getState().buildController).not.toBe(
              controller1,
            );
          });

          act(() => {
            useFlowStore.getState().stopBuilding();
          });

          expect(controller1.signal.aborted).toBe(true);
          expect(useFlowStore.getState().isBuilding).toBe(false);

          completeNodeUpdate("updating-node");
          await Promise.all([build1, build2]);

          expect(mockedRunFlow).not.toHaveBeenCalled();
        } finally {
          completeNodeUpdate("updating-node");
        }
      });

      it("invokes runFlowAGUI once pending node updates resolve when not cancelled", async () => {
        registerNodeUpdate("updating-node");
        mockedRunFlow.mockResolvedValueOnce(undefined);

        try {
          const buildPromise = useFlowStore.getState().buildFlow({});

          await waitFor(() => {
            expect(useFlowStore.getState().isBuilding).toBe(true);
          });
          expect(mockedRunFlow).not.toHaveBeenCalled();

          completeNodeUpdate("updating-node");
          await buildPromise;

          expect(mockedRunFlow).toHaveBeenCalledTimes(1);
          expect(mockedRunFlow).toHaveBeenCalledWith(
            expect.objectContaining({
              signal: expect.any(AbortSignal),
            }),
          );
        } finally {
          completeNodeUpdate("updating-node");
        }
      });
    });
  });

  describe("buildFlow — tool approval routes the run to the pausable path", () => {
    const agentNode = (template: Record<string, unknown>) =>
      ({
        ...mockNode,
        id: "Agent-1",
        data: {
          ...mockNode.data,
          id: "Agent-1",
          type: "Agent",
          node: { ...mockNode.data.node, template },
        },
      }) as AllNodeType;
    const catalogTemplate = (approval_actions: string[]) => ({
      tool_catalog: {
        type: "tool_catalog",
        value: [
          {
            id: "row-1",
            component_type: "URLComponent",
            status: true,
            actions: [
              {
                name: "fetch_content",
                tags: ["fetch_content"],
                status: true,
                approval_actions,
              },
            ],
          },
        ],
      },
    });
    let runFlowHITL: jest.Mock;
    let runFlowAGUI: jest.Mock;

    beforeAll(() => {
      const bridge = jest.requireMock(
        "@/controllers/API/agui/run-flow-bridge",
      ) as { runFlowAGUI: jest.Mock; runFlowHITL: jest.Mock };
      runFlowHITL = bridge.runFlowHITL;
      runFlowAGUI = bridge.runFlowAGUI;
      const flowsManager = jest.requireMock("../flowsManagerStore") as {
        default: {
          __setCurrentFlow: (flow: { id: string; name: string }) => void;
        };
      };
      flowsManager.default.__setCurrentFlow({ id: "flow-abc", name: "HITL" });
    });

    const buildWith = async (node: AllNodeType) => {
      runFlowHITL.mockReset();
      runFlowAGUI.mockReset();
      act(() => {
        useFlowStore.setState({
          nodes: [node],
          edges: [],
          buildInfo: null,
          flowBuildStatus: {},
          isBuilding: false,
          componentsToUpdate: [],
          playgroundPage: false,
        });
      });
      await useFlowStore.getState().buildFlow({ session: "s1" });
    };

    it("should_use_the_pausable_run_when_a_catalog_action_requires_approval", async () => {
      await buildWith(agentNode(catalogTemplate(["approve", "reject"])));

      expect(runFlowHITL).toHaveBeenCalledTimes(1);
      expect(runFlowAGUI).not.toHaveBeenCalled();
    });

    it("should_use_the_streaming_run_when_no_catalog_action_requires_approval", async () => {
      await buildWith(agentNode(catalogTemplate([])));

      expect(runFlowAGUI).toHaveBeenCalledTimes(1);
      expect(runFlowHITL).not.toHaveBeenCalled();
    });

    it("should_still_use_the_pausable_run_for_a_wired_tool_requiring_approval", async () => {
      await buildWith(
        agentNode({
          tools_metadata: { value: [{ approval_actions: ["approve"] }] },
        }),
      );

      expect(runFlowHITL).toHaveBeenCalledTimes(1);
    });

    it("should_use_the_pausable_run_when_the_approval_is_inside_a_group", async () => {
      const inner = agentNode(catalogTemplate(["approve"]));
      await buildWith({
        ...mockNode,
        id: "Group-1",
        data: {
          ...mockNode.data,
          id: "Group-1",
          type: "GroupNode",
          node: {
            ...mockNode.data.node,
            template: {},
            flow: { data: { nodes: [inner], edges: [] } },
          },
        },
      } as unknown as AllNodeType);

      expect(runFlowHITL).toHaveBeenCalledTimes(1);
      expect(runFlowAGUI).not.toHaveBeenCalled();
    });
  });

  describe("buildFlow — Human Input flow in the shareable playground", () => {
    const humanInputNode = {
      ...mockNode,
      id: "HumanInput-1",
      data: { ...mockNode.data, id: "HumanInput-1", type: "HumanInput" },
    } as AllNodeType;
    let runFlowHITL: jest.Mock;
    let runFlowAGUI: jest.Mock;

    beforeAll(() => {
      const bridge = jest.requireMock(
        "@/controllers/API/agui/run-flow-bridge",
      ) as { runFlowAGUI: jest.Mock; runFlowHITL: jest.Mock };
      runFlowHITL = bridge.runFlowHITL;
      runFlowAGUI = bridge.runFlowAGUI;
      const flowsManager = jest.requireMock("../flowsManagerStore") as {
        default: {
          __setCurrentFlow: (flow: {
            id: string;
            name: string;
            user_id: string;
          }) => void;
        };
      };
      flowsManager.default.__setCurrentFlow({
        id: "flow-abc",
        name: "HITL",
        user_id: "owner-1",
      });
    });

    beforeEach(() => {
      runFlowHITL.mockReset();
      runFlowAGUI.mockReset();
      act(() => {
        useFlowStore.setState({
          nodes: [humanInputNode],
          edges: [],
          buildInfo: null,
          flowBuildStatus: {},
          isBuilding: false,
          componentsToUpdate: [],
          playgroundPage: true,
        });
      });
    });

    it("tells an anonymous visitor the flow cannot run instead of failing silently", async () => {
      useUtilityStore.setState({ clientId: "client-123" });
      useAuthStore.setState({
        isAuthenticated: false,
        autoLogin: false,
        userData: null,
      });

      await useFlowStore.getState().buildFlow({ session: "s1" });

      expect(runFlowHITL).not.toHaveBeenCalled();
      expect(runFlowAGUI).not.toHaveBeenCalled();
      expect(mockSetErrorData).toHaveBeenCalledWith({
        title: "humanInput.sharedPlaygroundUnsupported",
      });
      expect(useFlowStore.getState().buildInfo).toEqual({
        success: false,
        error: ["humanInput.sharedPlaygroundUnsupported"],
      });
      expect(useFlowStore.getState().isBuilding).toBe(false);
    });

    it("runs the signed-in owner through the background path, filing messages under the playground flow id", async () => {
      const visitorFlowId = uuidv5("user:owner-1_flow-abc", uuidv5.DNS);
      useAuthStore.setState({
        isAuthenticated: true,
        autoLogin: false,
        userData: { id: "owner-1" },
      });

      await useFlowStore.getState().buildFlow({ session: "s1" });

      expect(runFlowHITL).toHaveBeenCalledWith(
        expect.objectContaining({
          flowId: "flow-abc",
          threadId: "s1",
          messageFlowId: visitorFlowId,
        }),
      );
    });

    it("tells a signed-in visitor who is not the owner the flow cannot run, without a request", async () => {
      useAuthStore.setState({
        isAuthenticated: true,
        autoLogin: false,
        userData: { id: "user-456" },
      });

      await useFlowStore.getState().buildFlow({ session: "s1" });

      expect(runFlowHITL).not.toHaveBeenCalled();
      expect(useFlowStore.getState().buildInfo).toEqual({
        success: false,
        error: ["humanInput.sharedPlaygroundUnsupported"],
      });
    });

    it("shows the same message when the owner's run is refused", async () => {
      useAuthStore.setState({
        isAuthenticated: true,
        autoLogin: false,
        userData: { id: "owner-1" },
      });
      runFlowHITL.mockRejectedValue({ response: { status: 404 } });

      await useFlowStore.getState().buildFlow({ session: "s1" });

      expect(useFlowStore.getState().buildInfo).toEqual({
        success: false,
        error: ["humanInput.sharedPlaygroundUnsupported"],
      });
      expect(useFlowStore.getState().isBuilding).toBe(false);
    });
  });

  describe("setNode broken-edge warning", () => {
    const sourceHandle = scapedJSONStringfy({
      id: "hitl",
      name: "branch_fallback",
      output_types: ["Message"],
      dataType: "HumanInput",
    });
    const targetHandle = scapedJSONStringfy({
      type: "str",
      fieldName: "input_value",
      id: "co",
      inputTypes: ["Message"],
    });

    const humanInputNode = (
      outputs: { name: string; display_name: string }[],
    ): AllNodeType =>
      ({
        id: "hitl",
        type: "genericNode",
        position: { x: 0, y: 0 },
        data: {
          id: "hitl",
          type: "HumanInput",
          node: {
            display_name: "Human Input",
            template: {},
            outputs: outputs.map((output) => ({
              ...output,
              types: ["Message"],
              group_outputs: true,
            })),
          },
        },
      }) as unknown as AllNodeType;

    const chatOutputNode = {
      id: "co",
      type: "genericNode",
      position: { x: 0, y: 0 },
      data: {
        id: "co",
        type: "ChatOutput",
        node: {
          display_name: "Chat Output",
          template: {
            input_value: {
              type: "str",
              input_types: ["Message"],
              display_name: "Inputs",
            },
          },
          outputs: [],
        },
      },
    } as unknown as AllNodeType;

    const fallbackEdge = {
      id: "edge-fallback",
      source: "hitl",
      target: "co",
      sourceHandle,
      targetHandle,
    } as unknown as EdgeType;

    const bothBranches = [
      { name: "branch_approve", display_name: "Approve" },
      { name: "branch_fallback", display_name: "Fallback" },
    ];

    const spyOnErrorData = () => {
      const setErrorData = jest.fn();
      jest.spyOn(useAlertStore, "getState").mockReturnValue({
        setErrorData,
        setSuccessData: jest.fn(),
      } as unknown as ReturnType<typeof useAlertStore.getState>);
      return setErrorData;
    };

    const seedFlow = () => {
      act(() => {
        useFlowStore.setState({
          nodes: [humanInputNode(bothBranches), chatOutputNode],
          edges: [fallbackEdge],
        });
      });
    };

    it("warns when a node edit drops a wired edge", () => {
      const setErrorData = spyOnErrorData();
      seedFlow();

      act(() => {
        useFlowStore
          .getState()
          .setNode(
            "hitl",
            humanInputNode([
              { name: "branch_approve", display_name: "Approve" },
            ]),
          );
      });

      expect(useFlowStore.getState().edges).toHaveLength(0);
      expect(setErrorData).toHaveBeenCalledWith(
        expect.objectContaining({ title: "flow.brokenEdgesWarning" }),
      );
    });

    it("does not warn when the edit keeps every wired handle", () => {
      const setErrorData = spyOnErrorData();
      seedFlow();

      act(() => {
        useFlowStore.getState().setNode("hitl", humanInputNode(bothBranches));
      });

      expect(useFlowStore.getState().edges).toHaveLength(1);
      expect(setErrorData).not.toHaveBeenCalled();
    });
  });
});
