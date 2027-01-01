import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type React from "react";
import { useRunInspectionStore } from "@/stores/runInspectionStore";
import type { AllNodeType } from "@/types/flow";
import InspectionPanel from "../index";

jest.mock("framer-motion", () => ({
  motion: {
    div: ({
      children,
      ...props
    }: React.PropsWithChildren<Record<string, unknown>>) => (
      <div {...props}>{children}</div>
    ),
  },
  AnimatePresence: ({ children }: React.PropsWithChildren) => <>{children}</>,
}));

jest.mock("@xyflow/react", () => ({
  Panel: ({
    children,
    ...props
  }: React.PropsWithChildren<Record<string, unknown>>) => (
    <div data-testid="xyflow-panel" {...props}>
      {children}
    </div>
  ),
}));

jest.mock("../components/InspectionPanelHeader", () => {
  return function MockInspectionPanelHeader({ tab }: { tab?: string }) {
    return <div data-testid="inspection-panel-header">{tab}</div>;
  };
});

jest.mock("../components/RunData/RunDataTab", () => {
  return function MockRunDataTab({ data }: { data?: { id?: string } }) {
    return <div data-testid="run-data-tab">Run data for {data?.id}</div>;
  };
});

jest.mock("../components/InspectionPanelFields", () => {
  return function MockInspectionPanelFields({
    data,
  }: {
    data?: { id?: string };
  }) {
    return (
      <div data-testid="inspection-panel-fields">
        Fields for {data?.id || "unknown"}
      </div>
    );
  };
});

jest.mock("@/components/ui/separator", () => ({
  Separator: () => <hr data-testid="separator" />,
}));

jest.mock("@/utils/utils", () => ({
  cn: (...classes: string[]) => classes.filter(Boolean).join(" "),
}));

describe("InspectionPanel", () => {
  beforeEach(() => {
    useRunInspectionStore.setState({ panelTab: "parameters" });
  });

  const createMockNode = (overrides: Partial<AllNodeType> = {}): AllNodeType =>
    ({
      id: "test-node-123",
      type: "genericNode",
      position: { x: 0, y: 0 },
      data: {
        id: "test-node-123",
        type: "TestComponent",
        node: { template: {}, display_name: "Test" },
      },
      ...overrides,
    }) as AllNodeType;

  it("renders header and fields for a selected generic node", () => {
    render(<InspectionPanel selectedNode={createMockNode()} />);

    expect(screen.getByTestId("inspection-panel-header")).toBeInTheDocument();
    expect(screen.getByTestId("inspection-panel-fields")).toBeInTheDocument();
    expect(screen.getByText(/Fields for test-node-123/)).toBeInTheDocument();
  });

  it("renders nothing when no node is selected", () => {
    render(<InspectionPanel selectedNode={null} />);

    expect(
      screen.queryByTestId("inspection-panel-header"),
    ).not.toBeInTheDocument();
  });

  it("renders nothing for non-generic nodes", () => {
    render(
      <InspectionPanel
        selectedNode={createMockNode({
          type: "noteNode",
        } as Partial<AllNodeType>)}
      />,
    );

    expect(
      screen.queryByTestId("inspection-panel-header"),
    ).not.toBeInTheDocument();
  });

  it("remounts fields when the selected node changes", () => {
    const { rerender } = render(
      <InspectionPanel selectedNode={createMockNode()} />,
    );
    expect(screen.getByText(/Fields for test-node-123/)).toBeInTheDocument();

    const otherNode = createMockNode();
    otherNode.id = "other-node-456";
    otherNode.data = { ...otherNode.data, id: "other-node-456" };
    rerender(<InspectionPanel selectedNode={otherNode} />);

    expect(screen.getByText(/Fields for other-node-456/)).toBeInTheDocument();
  });

  it("switches between the Parameters and Run data tabs", async () => {
    const user = userEvent.setup();
    render(<InspectionPanel selectedNode={createMockNode()} />);

    expect(screen.getByTestId("inspection-panel-header")).toHaveTextContent(
      "parameters",
    );
    expect(screen.queryByTestId("run-data-tab")).not.toBeInTheDocument();

    await user.click(screen.getByTestId("inspection-panel-tab-run-data"));

    expect(useRunInspectionStore.getState().panelTab).toBe("runData");
    expect(screen.getByTestId("inspection-panel-header")).toHaveTextContent(
      "runData",
    );
    expect(screen.getByTestId("run-data-tab")).toHaveTextContent(
      "Run data for test-node-123",
    );
    expect(
      screen.queryByTestId("inspection-panel-fields"),
    ).not.toBeInTheDocument();
  });

  it("keeps the Run data tab when another component is selected", () => {
    useRunInspectionStore.setState({ panelTab: "runData" });
    const { rerender } = render(
      <InspectionPanel selectedNode={createMockNode()} />,
    );

    const otherNode = createMockNode();
    otherNode.id = "other-node-456";
    otherNode.data = { ...otherNode.data, id: "other-node-456" };
    rerender(<InspectionPanel selectedNode={otherNode} />);

    expect(screen.getByTestId("run-data-tab")).toHaveTextContent(
      "Run data for other-node-456",
    );
  });

  it("shows only Run data on a canvas that cannot be edited", () => {
    render(<InspectionPanel selectedNode={createMockNode()} readOnly />);

    expect(screen.getByTestId("run-data-tab")).toBeInTheDocument();
    expect(screen.getByTestId("inspection-panel-header")).toHaveTextContent(
      "runData",
    );
    expect(
      screen.queryByTestId("inspection-panel-fields"),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByTestId("inspection-panel-tab-parameters"),
    ).not.toBeInTheDocument();
  });
});
