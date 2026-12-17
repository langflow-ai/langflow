import type { APIClassType } from "@/types/api";

const mockApiPost = jest.fn();
const mockGetNode = jest.fn();
const mockFlowState: {
  currentFlowId: string | undefined;
  currentFlow: { folder_id?: string } | undefined;
} = {
  currentFlowId: "flow-one",
  currentFlow: { folder_id: "project-one" },
};

jest.mock("@/controllers/API/api", () => ({
  api: { post: mockApiPost },
}));

jest.mock("@/controllers/API/helpers/constants", () => ({
  getURL: jest.fn(() => "/api/v1/custom_component/update"),
}));

jest.mock("@/stores/flowsManagerStore", () => {
  const store = (selector: (state: typeof mockFlowState) => unknown) =>
    selector(mockFlowState);
  store.getState = () => mockFlowState;
  return { __esModule: true, default: store };
});

jest.mock("@/stores/flowStore", () => ({
  __esModule: true,
  default: (selector: (state: { getNode: typeof mockGetNode }) => unknown) =>
    selector({ getNode: mockGetNode }),
}));

jest.mock("@/stores/utilityStore", () => ({
  useUtilityStore: {
    getState: () => ({ allowCustomComponents: true }),
  },
}));

jest.mock("@/controllers/API/services/request-processor", () => ({
  UseRequestProcessor: jest.fn(() => ({
    mutate: jest.fn(
      (_key: unknown, mutationFn: (payload: unknown) => Promise<unknown>) => ({
        mutateAsync: mutationFn,
      }),
    ),
  })),
}));

import { usePostTemplateValue } from "../use-post-template-value";

const node = {
  template: {
    code: { value: "class ScopedComponent: pass" },
    model: { value: "model-a" },
  },
} as unknown as APIClassType;

describe("usePostTemplateValue scope continuity", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockFlowState.currentFlowId = "flow-one";
    mockFlowState.currentFlow = { folder_id: "project-one" };
    mockGetNode.mockReturnValue({ data: { node } });
  });

  it("retains the selected class when refreshing a multi-class component", async () => {
    const selectedNode = {
      ...node,
      metadata: { component_class_name: "Second" },
    } as unknown as APIClassType;
    mockApiPost.mockResolvedValueOnce({ data: selectedNode });
    const mutation = usePostTemplateValue({
      parameterId: "model",
      nodeId: "shared-node",
      node: selectedNode,
    });

    await mutation.mutateAsync({ value: "model-b" });

    expect(mockApiPost).toHaveBeenCalledWith(
      expect.any(String),
      expect.objectContaining({
        frontend_node: { metadata: { component_class_name: "Second" } },
        template: expect.objectContaining({
          _frontend_node_id: { value: "shared-node" },
          _frontend_node_flow_id: { value: "flow-one" },
        }),
      }),
    );
  });

  it("sends the previous MCP server separately from the edited template", async () => {
    const savedNode = {
      ...node,
      template: {
        ...node.template,
        mcp_server: { value: { name: "old-server" } },
      },
    } as unknown as APIClassType;
    mockApiPost.mockResolvedValueOnce({ data: savedNode });
    const mutation = usePostTemplateValue({
      parameterId: "mcp_server",
      nodeId: "shared-node",
      node: savedNode,
    });

    await mutation.mutateAsync({
      value: { name: "new-server" },
      template: {
        ...savedNode.template,
        mcp_server: {
          ...savedNode.template.mcp_server,
          value: { name: "new-server" },
        },
      },
    });

    expect(mockApiPost).toHaveBeenCalledWith(
      expect.any(String),
      expect.objectContaining({
        field_value: { name: "new-server" },
        template: expect.objectContaining({
          mcp_server: expect.objectContaining({
            value: { name: "new-server" },
          }),
          _frontend_node_previous_mcp_server: { value: "old-server" },
        }),
      }),
    );
  });

  it("drops the echoed previous model from the response (LE-3740)", async () => {
    const previousModel = { value: [{ name: "gpt-4o", provider: "OpenAI" }] };
    mockApiPost.mockResolvedValueOnce({
      data: {
        ...node,
        template: {
          ...node.template,
          _frontend_node_previous_model: previousModel,
        },
      },
    });
    const mutation = usePostTemplateValue({
      parameterId: "model",
      nodeId: "shared-node",
      node,
    });

    const response = await mutation.mutateAsync({
      value: "model-b",
      template: {
        ...node.template,
        _frontend_node_previous_model: previousModel,
      } as unknown as APIClassType["template"],
    });

    expect(mockApiPost).toHaveBeenCalledWith(
      expect.any(String),
      expect.objectContaining({
        template: expect.objectContaining({
          _frontend_node_previous_model: previousModel,
        }),
      }),
    );
    expect(response?.template._frontend_node_previous_model).toBeUndefined();
  });

  it("does not start a request after the captured flow scope becomes stale", async () => {
    const mutation = usePostTemplateValue({
      parameterId: "model",
      nodeId: "shared-node",
      node,
    });
    mockFlowState.currentFlowId = "flow-two";
    mockFlowState.currentFlow = { folder_id: "project-two" };

    await expect(mutation.mutateAsync({ value: "model-b" })).resolves.toBe(
      undefined,
    );
    expect(mockApiPost).not.toHaveBeenCalled();
  });

  it("discards a deferred response after switching to a same-id node in another scope", async () => {
    let resolveResponse: ((value: unknown) => void) | undefined;
    mockApiPost.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveResponse = resolve;
        }),
    );
    const mutation = usePostTemplateValue({
      parameterId: "model",
      nodeId: "shared-node",
      node,
    });

    const pending = mutation.mutateAsync({ value: "model-b" });
    await Promise.resolve();
    expect(mockApiPost).toHaveBeenCalledTimes(1);

    mockFlowState.currentFlowId = "flow-two";
    mockFlowState.currentFlow = { folder_id: "project-two" };
    resolveResponse?.({
      data: {
        ...node,
        template: {
          ...node.template,
          model: { value: "scope-a-model" },
        },
      },
    });

    await expect(pending).resolves.toBe(undefined);
  });
});
