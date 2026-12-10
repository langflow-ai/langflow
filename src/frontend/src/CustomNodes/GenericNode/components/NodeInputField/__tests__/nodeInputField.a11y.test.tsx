import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ReactFlowProvider } from "@xyflow/react";
import { useFieldMappingStore } from "@/stores/fieldMappingStore";
import type { NodeDataType } from "@/types/flow";
import {
  mappedEdge,
  sourceNode,
  TARGET_ID,
  targetHandleFor,
  targetNode,
} from "@/utils/__tests__/field-mapping-fixtures";
import { axe } from "@/utils/a11y-test";
import NodeInputField from "..";

jest.mock("@/contexts/permissionsContext", () => ({
  useIsFlowReadOnly: () => false,
}));

jest.mock("@/stores/darkStore", () => ({
  __esModule: true,
  useDarkStore: (selector: (state: unknown) => unknown) =>
    selector({ dark: false }),
}));

jest.mock("@/stores/authStore", () => ({
  __esModule: true,
  default: (selector: (state: unknown) => unknown) =>
    selector({ isAuthenticated: true }),
}));

jest.mock("@/stores/typesStore", () => ({
  useTypesStore: (selector: (state: unknown) => unknown) =>
    selector({ data: {} }),
}));

jest.mock("@/hooks/use-is-auto-login", () => ({
  useIsAutoLogin: () => false,
}));

jest.mock("@/controllers/API/queries/nodes/use-post-template-value", () => ({
  usePostTemplateValue: () => ({ mutate: jest.fn(), mutateAsync: jest.fn() }),
}));

jest.mock("@/CustomNodes/hooks/use-handle-node-class", () => ({
  __esModule: true,
  default: () => ({ handleNodeClass: jest.fn() }),
}));

jest.mock("@/CustomNodes/hooks/use-handle-new-value", () => ({
  __esModule: true,
  default: () => ({ handleOnNewValue: jest.fn() }),
}));

jest.mock("@/CustomNodes/hooks/use-fetch-data-on-mount", () => ({
  __esModule: true,
  default: () => undefined,
}));

// custom-parameter.tsx itself (CustomParameterComponent, the real
// getCustomParameterTitle that applies id={labelId} to the visible label —
// the chokepoint gap 3 depends on — and CustomParameterLabel) is kept
// entirely real. Only ParameterRenderComponent, the actual root of the
// ~37-widget dispatch tree (already covered by gap 3's own 461 tests), is
// stubbed — its own dependency chain pulls in nanoid (ESM-only, not
// transformable under this Jest config) via mcpComponent's addMcpServerModal,
// so requireActual-ing custom-parameter.tsx and overriding just
// CustomParameterComponent doesn't avoid that: the heavy import still runs
// at module-eval time regardless of what gets exported afterward.
jest.mock("@/components/core/parameterRenderComponent", () => ({
  __esModule: true,
  ParameterRenderComponent: (props: { ariaLabelledBy?: string }) => (
    <div
      data-testid="mock-parameter-component"
      data-aria-labelledby={props.ariaLabelledBy}
    />
  ),
}));

const mockFlowStoreState: Record<string, unknown> = {
  currentFlow: { id: "flow-1", name: "My Flow", locked: false },
  edges: [],
  handleDragging: undefined,
  filterType: undefined,
  setHandleDragging: jest.fn(),
  setFilterType: jest.fn(),
  setFilterComponent: jest.fn(),
  setFilterEdge: jest.fn(),
  onConnect: jest.fn(),
  getNode: jest.fn(),
  nodes: [],
};

jest.mock("@/stores/flowStore", () => {
  const useFlowStore = (
    selector?: (state: typeof mockFlowStoreState) => unknown,
  ) => (selector ? selector(mockFlowStoreState) : mockFlowStoreState);
  useFlowStore.getState = () => mockFlowStoreState;

  return {
    __esModule: true,
    default: useFlowStore,
  };
});

const baseData = {
  id: "node-1",
  type: "SomeComponent",
  node: {
    template: {
      input_value: {
        type: "str",
        required: true,
        value: "hello",
      },
    },
  },
} as unknown as NodeDataType;

const baseProps = {
  id: {
    fieldName: "input_value",
    id: "node-1",
    inputTypes: ["Message"],
    type: "",
  },
  data: baseData,
  tooltipTitle: "Message",
  title: "Input Value",
  colors: ["red"],
  colorName: ["red"],
  type: "str",
  name: "input_value",
  required: true,
  optionalHandle: null,
  info: "",
  proxy: undefined,
  showNode: true,
};

describe("NodeInputField", () => {
  it("should_have_no_axe_violations", async () => {
    const { container } = render(
      <ReactFlowProvider>
        <NodeInputField {...baseProps} />
      </ReactFlowProvider>,
    );

    expect(await axe(container)).toHaveNoViolations();
  });

  // Regression guard for the gap 3 chokepoint: the visible label must
  // carry an id, and that same id must reach the field widget's
  // ariaLabelledBy — this is the thing every one of the 37 widgets
  // downstream depends on.
  it("links the visible label to the field widget via a shared id", () => {
    render(
      <ReactFlowProvider>
        <NodeInputField {...baseProps} />
      </ReactFlowProvider>,
    );

    const labelId = "node-node-1-field-input_value-label";
    expect(document.getElementById(labelId)).toHaveTextContent("Input Value");
    expect(screen.getByTestId("mock-parameter-component")).toHaveAttribute(
      "data-aria-labelledby",
      labelId,
    );
  });

  it("marks a required field for assistive tech without duplicating the asterisk visually", () => {
    render(
      <ReactFlowProvider>
        <NodeInputField {...baseProps} />
      </ReactFlowProvider>,
    );

    expect(screen.getAllByText("*")[0]).toHaveAttribute("aria-hidden", "true");
  });

  it("shows which upstream field a mapped input receives", async () => {
    const target = targetNode();
    Object.assign(mockFlowStoreState, {
      edges: [mappedEdge("to_number")],
      nodes: [sourceNode(), target],
      flowPool: {},
    });
    try {
      const { container } = render(
        <ReactFlowProvider>
          <NodeInputField
            {...baseProps}
            id={{ ...baseProps.id, fieldName: "to_number", id: TARGET_ID }}
            data={target.data}
            name="to_number"
            title="To number"
          />
        </ReactFlowProvider>,
      );

      expect(
        screen.getByTestId("field-mapping-chip-to_number"),
      ).toHaveTextContent("payload.data.from");
      expect(await axe(container)).toHaveNoViolations();
    } finally {
      Object.assign(mockFlowStoreState, { edges: [], nodes: [] });
    }
  });

  describe("a field without a handle", () => {
    const renderField = (
      fieldName: "retries" | "recipient" | "api_key",
      props: Record<string, unknown> = {},
    ) => {
      const target = targetNode();
      const title =
        fieldName === "retries"
          ? "Retries"
          : fieldName === "recipient"
            ? "Recipient"
            : "API key";
      return render(
        <ReactFlowProvider>
          <NodeInputField
            {...baseProps}
            id={targetHandleFor(fieldName)}
            data={target.data}
            name={fieldName}
            title={title}
            type={target.data.node!.template[fieldName].type}
            required={false}
            displayHandle={false}
            {...props}
          />
        </ReactFlowProvider>,
      );
    };

    beforeEach(() => {
      Object.assign(mockFlowStoreState, {
        nodes: [sourceNode(), targetNode()],
        flowPool: {},
      });
      useFieldMappingStore.setState({ request: null });
    });

    afterEach(() => {
      Object.assign(mockFlowStoreState, {
        edges: [],
        nodes: [],
        currentFlow: { id: "flow-1", name: "My Flow", locked: false },
      });
    });

    it("offers to map a field into it", async () => {
      const user = userEvent.setup();
      const { container } = renderField("retries");

      const action = screen.getByRole("button", {
        name: "Map a field into Retries",
      });
      await user.click(action);

      expect(useFieldMappingStore.getState().request).toEqual({
        mode: "field",
        nodeId: TARGET_ID,
        fieldName: "retries",
      });
      expect(await axe(container)).toHaveNoViolations();
    });

    it("shows the path chip instead once a field is mapped", () => {
      Object.assign(mockFlowStoreState, { edges: [mappedEdge("recipient")] });
      renderField("recipient", { displayHandle: true });

      expect(
        screen.getByTestId("field-mapping-chip-recipient"),
      ).toHaveTextContent("payload.data.from");
      expect(screen.queryByTestId("field-mapping-map-recipient")).toBeNull();
    });

    it("offers nothing on a field that has a handle or can't take a field", () => {
      renderField("recipient", { displayHandle: true });
      expect(screen.queryByTestId("field-mapping-map-recipient")).toBeNull();

      renderField("api_key");
      expect(screen.queryByTestId("field-mapping-map-api_key")).toBeNull();
    });

    it("offers nothing on a locked flow", () => {
      Object.assign(mockFlowStoreState, {
        currentFlow: { id: "flow-1", name: "My Flow", locked: true },
      });
      renderField("retries");

      expect(screen.queryByTestId("field-mapping-map-retries")).toBeNull();
    });
  });
});
