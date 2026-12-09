import { act, render, screen } from "@testing-library/react";
import useFlowStore from "@/stores/flowStore";
import {
  mappedEdge,
  TARGET_ID,
  targetNode,
} from "@/utils/__tests__/field-mapping-fixtures";
import RenderInputParameters from "..";

const updateNodeInternals = jest.fn();

jest.mock("@xyflow/react", () => ({
  useUpdateNodeInternals: () => updateNodeInternals,
}));

jest.mock("../../NodeInputField", () => ({
  __esModule: true,
  default: ({
    name,
    displayHandle,
  }: {
    name: string;
    displayHandle: boolean;
  }) => (
    <div data-testid={`field-${name}`} data-display-handle={displayHandle} />
  ),
}));

const renderTarget = () =>
  render(
    <RenderInputParameters
      data={targetNode().data}
      types={{}}
      isToolMode={false}
      showNode={true}
      shownOutputs={[]}
      showHiddenOutputs={false}
    />,
  );

const displaysHandle = (fieldName: string) =>
  screen.getByTestId(`field-${fieldName}`).getAttribute("data-display-handle");

beforeEach(() => {
  updateNodeInternals.mockClear();
  useFlowStore.setState({ edges: [] });
});

describe("a field without a handle that receives a mapped field", () => {
  it("shows a handle only while the mapping edge exists", () => {
    renderTarget();
    expect(displaysHandle("recipient")).toBe("false");
    expect(displaysHandle("to_number")).toBe("true");

    act(() => useFlowStore.setState({ edges: [mappedEdge("recipient")] }));
    expect(displaysHandle("recipient")).toBe("true");
    expect(displaysHandle("retries")).toBe("false");

    act(() => useFlowStore.setState({ edges: [] }));
    expect(displaysHandle("recipient")).toBe("false");
  });

  it("measures the node's handles again when one appears or goes", () => {
    renderTarget();
    expect(updateNodeInternals).not.toHaveBeenCalled();

    act(() => useFlowStore.setState({ edges: [mappedEdge("recipient")] }));
    expect(updateNodeInternals).toHaveBeenCalledTimes(1);
    expect(updateNodeInternals).toHaveBeenCalledWith(TARGET_ID);

    // Another edge into a field that already has a handle changes nothing.
    act(() =>
      useFlowStore.setState({
        edges: [mappedEdge("recipient"), mappedEdge("to_number", null, "e2")],
      }),
    );
    expect(updateNodeInternals).toHaveBeenCalledTimes(1);

    act(() => useFlowStore.setState({ edges: [] }));
    expect(updateNodeInternals).toHaveBeenCalledTimes(2);
  });

  it("shows no handle for an edge into the field that passes the whole output", () => {
    useFlowStore.setState({ edges: [mappedEdge("recipient", null)] });
    renderTarget();

    expect(displaysHandle("recipient")).toBe("false");
  });
});
