import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Position, ReactFlowProvider } from "@xyflow/react";
import { useFieldMappingStore } from "@/stores/fieldMappingStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type { EdgeType, FlowType } from "@/types/flow";
import {
  mappedEdge,
  SOURCE_ID,
  sourceNode,
  TARGET_ID,
  type TargetFieldName,
  targetNode,
} from "@/utils/__tests__/field-mapping-fixtures";
import { DefaultEdge } from "../index";

const setEdges = jest.fn();
const takeSnapshot = jest.fn();

function renderEdge(edge: EdgeType, { locked = false } = {}) {
  useFlowStore.setState({
    nodes: [sourceNode(), targetNode()],
    edges: [edge],
    flowPool: {},
    setEdges,
    currentFlow: locked
      ? ({ id: "flow-1", locked: true } as FlowType)
      : undefined,
  });
  render(
    <ReactFlowProvider>
      <svg>
        <DefaultEdge
          id={edge.id}
          source={SOURCE_ID}
          target={TARGET_ID}
          sourceX={0}
          sourceY={0}
          targetX={100}
          targetY={100}
          sourceHandleId={edge.sourceHandle}
          targetHandleId={edge.targetHandle}
          sourcePosition={Position.Right}
          targetPosition={Position.Left}
        />
      </svg>
    </ReactFlowProvider>,
  );
  fireEvent.contextMenu(screen.getByTestId("edge-context-menu-trigger"));
}

const edgeInto = (field: TargetFieldName, mapped = true) =>
  mappedEdge(field, mapped ? undefined : null);

beforeEach(() => {
  jest.clearAllMocks();
  useFieldMappingStore.setState({ request: null });
  useFlowsManagerStore.setState({ takeSnapshot });
});

describe("DefaultEdge field mapping menu", () => {
  it("offers to edit the field of a mapped edge", async () => {
    const user = userEvent.setup();
    renderEdge(edgeInto("to_number"));

    await user.click(
      await screen.findByRole("menuitem", { name: "Edit field" }),
    );

    expect(useFieldMappingStore.getState().request).toEqual({
      mode: "edit",
      edgeId: "edge-1",
    });
    // A text input can't take the whole Data output.
    expect(
      screen.queryByRole("menuitem", { name: "Use whole output" }),
    ).toBeNull();
  });

  it("goes back to the whole output where the types match", async () => {
    const user = userEvent.setup();
    const edge = edgeInto("payload");
    renderEdge(edge);

    await user.click(
      await screen.findByRole("menuitem", { name: "Use whole output" }),
    );

    expect(takeSnapshot).toHaveBeenCalled();
    const [updated] = setEdges.mock.calls[0][0] as EdgeType[];
    expect(updated.id).toBe(edge.id);
    expect(updated.data).not.toHaveProperty("fieldMapping");
  });

  it("offers to map a field on an edge that passes the whole output", async () => {
    renderEdge(edgeInto("payload", false));

    expect(
      await screen.findByRole("menuitem", { name: "Map a field" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("menuitem", { name: "Use whole output" }),
    ).toBeNull();
  });

  it("offers nothing new on a locked flow", async () => {
    renderEdge(edgeInto("to_number"), { locked: true });

    expect(
      await screen.findByRole("menuitem", { name: "Delete" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: "Edit field" })).toBeNull();
  });
});
