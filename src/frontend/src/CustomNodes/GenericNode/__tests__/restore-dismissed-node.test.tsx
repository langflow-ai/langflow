import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useHotkeys } from "react-hotkeys-hook";
import { useAgentActivityStore } from "@/stores/agentActivityStore";
import type { OutputFieldType } from "@/types/api";
import GenericNode from "../index";

const mockUpdateNodeInternals = jest.fn();
const mockValidateComponentCode = jest.fn();
const mockUpdateNodeCode = jest.fn();
const mockProcessNodeAdvancedFields = jest.fn();
const mockSetErrorData = jest.fn();
const mockTakeSnapshot = jest.fn();
const mockDeleteNode = jest.fn();
const mockSetNode = jest.fn();
const mockSetEdges = jest.fn();
const mockRemoveDismissedNodes = jest.fn();
const mockRegisterNodeUpdate = jest.fn();
const mockCompleteNodeUpdate = jest.fn();

type MockFlowStoreState = {
  deleteNode: typeof mockDeleteNode;
  setNode: typeof mockSetNode;
  edges: unknown[];
  setEdges: typeof mockSetEdges;
  dismissedNodes: string[];
  addDismissedNodes: jest.Mock;
  removeDismissedNodes: typeof mockRemoveDismissedNodes;
  dismissedNodesLegacy: string[];
  addDismissedNodesLegacy: jest.Mock;
  componentsToUpdate: Array<{
    id: string;
    outdated: boolean;
    blocked: boolean;
    breakingChange: boolean;
    userEdited: boolean;
    retired?: boolean;
  }>;
  nodes: Array<{ id: string; selected: boolean }>;
  rightClickedNodeId: null;
  currentFlow?: { id: string; locked: boolean };
};

let mockTemplates: Record<string, { template: { code: { value: string } } }>;
let mockFlowStoreState: MockFlowStoreState;

jest.mock("@xyflow/react", () => ({
  useUpdateNodeInternals: () => mockUpdateNodeInternals,
}));

jest.mock("react-hotkeys-hook", () => ({
  useHotkeys: jest.fn(),
}));

jest.mock("zustand/react/shallow", () => ({
  useShallow: (selector: (state: unknown) => unknown) => selector,
}));

jest.mock("@/components/common/genericIconComponent", () => ({
  __esModule: true,
  default: () => null,
}));

jest.mock(
  "@/controllers/API/queries/nodes/use-post-validate-component-code",
  () => ({
    usePostValidateComponentCode: () => ({
      mutateAsync: mockValidateComponentCode,
    }),
  }),
);

jest.mock("@/shared/hooks/use-alternate", () => ({
  useAlternate: () => [false, jest.fn(), jest.fn()],
}));

jest.mock("../../../pages/FlowPage/components/nodeToolbarComponent", () => ({
  __esModule: true,
  default: ({
    isOutdated,
    isUserEdited,
    updateNode,
  }: {
    isOutdated: boolean;
    isUserEdited: boolean;
    updateNode: () => void;
  }) =>
    isOutdated ? (
      <div>
        <span>{isUserEdited ? "Restore" : "Update"}</span>
        <button data-testid="restore-node-button" onClick={updateNode}>
          Restore Node
        </button>
      </div>
    ) : null,
}));

jest.mock("../../../shared/hooks/use-change-on-unfocus", () => ({
  useChangeOnUnfocus: jest.fn(),
}));

jest.mock("../../../stores/alertStore", () => ({
  __esModule: true,
  default: (selector: (state: unknown) => unknown) =>
    selector({
      setErrorData: mockSetErrorData,
    }),
}));

jest.mock("../../../stores/flowStore", () => {
  const useFlowStore = (
    selector?: (state: typeof mockFlowStoreState) => unknown,
  ) => (selector ? selector(mockFlowStoreState) : mockFlowStoreState);
  useFlowStore.getState = () => mockFlowStoreState;

  return {
    __esModule: true,
    default: useFlowStore,
    registerNodeUpdate: (nodeId: string) => mockRegisterNodeUpdate(nodeId),
    completeNodeUpdate: (nodeId: string) => mockCompleteNodeUpdate(nodeId),
  };
});

jest.mock("../../../stores/flowsManagerStore", () => ({
  __esModule: true,
  default: (selector: (state: unknown) => unknown) =>
    selector({
      takeSnapshot: mockTakeSnapshot,
    }),
}));

jest.mock("../../../stores/utilityStore", () => ({
  useUtilityStore: (selector: (state: unknown) => unknown) =>
    selector({
      allowCustomComponents: true,
    }),
}));

jest.mock("../../../stores/shortcuts", () => ({
  useShortcutsStore: (selector: (state: unknown) => unknown) =>
    selector({
      shortcuts: [],
    }),
}));

jest.mock("../../../stores/typesStore", () => ({
  useTypesStore: (selector: (state: unknown) => unknown) =>
    selector({
      types: {},
      templates: mockTemplates,
    }),
}));

jest.mock("../../hooks/use-update-node-code", () => ({
  __esModule: true,
  default: () => mockUpdateNodeCode,
}));

jest.mock("../../helpers/process-node-advanced-fields", () => ({
  processNodeAdvancedFields: (...args: unknown[]) =>
    mockProcessNodeAdvancedFields(...args),
}));

jest.mock("../components/NodeDescription", () => ({
  __esModule: true,
  default: () => null,
}));

jest.mock("../components/NodeName", () => ({
  __esModule: true,
  default: () => null,
}));

jest.mock("../components/NodeOutputParameter/NodeOutputs", () => ({
  __esModule: true,
  default: () => null,
}));

jest.mock("../components/NodeLegacyComponent", () => ({
  __esModule: true,
  default: () => null,
}));

jest.mock("../components/nodeIcon", () => ({
  NodeIcon: () => null,
}));

jest.mock("../components/RenderInputParameters", () => ({
  __esModule: true,
  default: () => null,
}));

jest.mock("../hooks/use-get-build-status", () => ({
  useBuildStatus: () => null,
}));

jest.mock("@/customization/components/custom-NodeStatus", () => ({
  CustomNodeStatus: () => null,
}));

jest.mock("@/modals/updateComponentModal", () => ({
  __esModule: true,
  default: ({ open, onUpdateNode }) =>
    open ? (
      <button type="button" onClick={() => void onUpdateNode()}>
        Confirm restore
      </button>
    ) : null,
}));

jest.mock("@/utils/reactflowUtils", () => ({
  scapedJSONStringfy: jest.fn(),
}));

jest.mock("@/utils/utils", () => ({
  cn: (...classes: string[]) => classes.filter(Boolean).join(" "),
  classNames: (...classes: string[]) => classes.filter(Boolean).join(" "),
}));

describe("GenericNode dismissed update recovery", () => {
  beforeEach(() => {
    jest.clearAllMocks();

    mockTemplates = {
      Prompt: {
        template: {
          code: { value: "server_code" },
        },
      },
    };

    mockFlowStoreState = {
      deleteNode: mockDeleteNode,
      setNode: mockSetNode,
      edges: [],
      setEdges: mockSetEdges,
      dismissedNodes: ["node-1"],
      addDismissedNodes: jest.fn(),
      removeDismissedNodes: mockRemoveDismissedNodes,
      dismissedNodesLegacy: [],
      addDismissedNodesLegacy: jest.fn(),
      componentsToUpdate: [
        {
          id: "node-1",
          outdated: true,
          blocked: false,
          breakingChange: false,
          userEdited: true,
        },
      ],
      nodes: [
        {
          id: "node-1",
          selected: true,
        },
      ],
      rightClickedNodeId: null,
    };

    mockProcessNodeAdvancedFields.mockReturnValue({
      display_name: "Prompt",
      description: "Prompt node",
      template: {
        code: { value: "server_code" },
      },
      outputs: [],
    });

    mockValidateComponentCode.mockResolvedValue({
      data: {
        display_name: "Prompt",
        description: "Prompt node",
        template: {
          code: { value: "server_code" },
        },
        outputs: [],
      },
      type: "Prompt",
    });
  });

  it("restores a dismissed outdated node through the single-node update flow", async () => {
    const user = userEvent.setup();

    render(
      <GenericNode
        selected={true}
        data={{
          id: "node-1",
          type: "Prompt",
          node: {
            display_name: "Prompt",
            description: "Prompt node",
            documentation: "",
            template: {
              code: {
                type: "code",
                required: true,
                list: false,
                show: true,
                readonly: false,
                value: "old_code",
              },
            },
            outputs: [],
          },
        }}
      />,
    );

    expect(screen.getByText("Restore")).toBeInTheDocument();

    await user.click(screen.getByTestId("restore-node-button"));
    expect(mockValidateComponentCode).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Confirm restore" }));

    await waitFor(() => {
      expect(mockTakeSnapshot).toHaveBeenCalled();
      expect(mockRegisterNodeUpdate).toHaveBeenCalledWith("node-1");
      expect(mockUpdateNodeCode).toHaveBeenCalledWith(
        expect.any(Object),
        "server_code",
        "code",
        "Prompt",
      );
      expect(mockRemoveDismissedNodes).toHaveBeenCalledWith(["node-1"]);
      expect(mockCompleteNodeUpdate).toHaveBeenCalledWith("node-1");
    });
  });

  it("marks the component an outside agent is changing", () => {
    const { container } = render(
      <GenericNode
        selected={false}
        data={{
          id: "node-1",
          type: "Prompt",
          node: {
            display_name: "Prompt",
            description: "Prompt node",
            documentation: "",
            template: {},
            outputs: [],
          },
        }}
      />,
    );
    expect(container.querySelector("[data-agent-touched]")).toBeNull();
    expect(screen.queryByTestId("agent-touched-badge")).toBeNull();

    act(() => useAgentActivityStore.getState().markTouched(["node-1"]));

    expect(container.querySelector("[data-agent-touched]")).not.toBeNull();
    expect(screen.getByTestId("agent-touched-badge")).toBeInTheDocument();
    act(() => useAgentActivityStore.getState().clearTouched());
    expect(screen.queryByTestId("agent-touched-badge")).toBeNull();
  });

  it("requires confirmation when an update drops saved tool settings", async () => {
    const user = userEvent.setup();
    mockFlowStoreState.dismissedNodes = [];
    mockFlowStoreState.componentsToUpdate[0].userEdited = false;
    const toolField = {
      type: "table",
      required: false,
      list: false,
      show: false,
      readonly: false,
      value: [{ name: "search", description: "Search my memory" }],
    };
    mockProcessNodeAdvancedFields.mockReturnValue({
      template: { tools_metadata: { ...toolField, value: [] } },
      outputs: [],
    });

    render(
      <GenericNode
        selected={true}
        data={{
          id: "node-1",
          type: "Prompt",
          node: {
            display_name: "Memory Base",
            description: "Memory node",
            documentation: "",
            template: { tools_metadata: toolField },
            outputs: [],
          },
        }}
      />,
    );

    await user.click(screen.getByTestId("update-button"));
    const confirm = await screen.findByRole("button", {
      name: "Confirm restore",
    });
    expect(mockTakeSnapshot).not.toHaveBeenCalled();
    expect(mockUpdateNodeCode).not.toHaveBeenCalled();

    await user.click(confirm);
    await waitFor(() => expect(mockUpdateNodeCode).toHaveBeenCalledTimes(1));
  });

  it("offers no update for a retired component, from the toolbar or the shortcut", () => {
    // A retired component has nothing to update to: its bar names the replacement.
    mockFlowStoreState.componentsToUpdate[0].retired = true;

    render(
      <GenericNode
        selected={true}
        data={{
          id: "node-1",
          type: "Prompt",
          node: {
            display_name: "Prompt",
            description: "Prompt node",
            documentation: "",
            template: {
              code: {
                type: "code",
                required: true,
                list: false,
                show: true,
                readonly: false,
                value: "old_code",
              },
            },
            outputs: [],
          },
        }}
      />,
    );

    expect(screen.queryByText("Restore")).not.toBeInTheDocument();

    // GenericNode registers one hotkey: the update shortcut.
    const updateShortcut = (useHotkeys as jest.Mock).mock.calls.at(-1)[1];
    act(() => updateShortcut());
    expect(mockValidateComponentCode).not.toHaveBeenCalled();
  });

  it("offers no toolbar or update shortcut on a locked flow", () => {
    // A locked flow lets the builder select a component to inspect its run
    // data, but nothing on the node may change it.
    mockFlowStoreState.componentsToUpdate[0].userEdited = false;
    mockFlowStoreState.currentFlow = { id: "flow-1", locked: true };

    render(
      <GenericNode
        selected={true}
        data={{
          id: "node-1",
          type: "Prompt",
          node: {
            display_name: "Prompt",
            description: "Prompt node",
            documentation: "",
            template: {
              code: {
                type: "code",
                required: true,
                list: false,
                show: true,
                readonly: false,
                value: "old_code",
              },
            },
            outputs: [],
          },
        }}
      />,
    );

    expect(screen.queryByTestId("restore-node-button")).not.toBeInTheDocument();

    const updateShortcut = (useHotkeys as jest.Mock).mock.calls.at(-1)[1];
    act(() => updateShortcut());
    expect(mockValidateComponentCode).not.toHaveBeenCalled();
    expect(
      screen.queryByRole("button", { name: "Confirm restore" }),
    ).not.toBeInTheDocument();
  });

  it("selects the first visible output when no output is selected", async () => {
    const outputs: OutputFieldType[] = [
      {
        name: "response",
        display_name: "Response",
        types: ["Message"],
      },
      {
        name: "agent",
        display_name: "Agent",
        types: ["Agent"],
      },
    ];
    const nodeData = {
      id: "node-1",
      type: "Prompt",
      selected_output: undefined as string | undefined,
      node: {
        display_name: "Prompt",
        description: "Prompt node",
        documentation: "",
        template: {},
        outputs,
      },
    };
    const existingNode = { data: nodeData };
    let updatedNode = existingNode;

    mockSetEdges.mockImplementation(
      (updater: (edges: unknown[]) => unknown[]) => updater([]),
    );
    mockSetNode.mockImplementation(
      (
        _nodeId: string,
        updater: (node: typeof existingNode) => typeof existingNode,
      ) => {
        updatedNode = updater(existingNode);
      },
    );

    render(<GenericNode selected={false} data={nodeData} />);

    await waitFor(() => {
      expect(updatedNode.data.selected_output).toBe("response");
      expect(updatedNode.data.node.outputs[0].selected).toBe("Message");
    });
  });
});
