import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import {
  type Edge,
  type Node,
  type OnSelectionChangeParams,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useEdgesState,
  useNodesState,
} from "@xyflow/react";
import { getCanvasSelection } from "../utils/get-canvas-selection";

function Field() {
  return <input aria-label="Field" />;
}

const nodeTypes = { genericNode: Field };

const initialNodes: Node[] = [
  {
    id: "Parser-ab12c",
    type: "genericNode",
    position: { x: 0, y: 0 },
    data: {},
  },
  {
    id: "ChatOutput-x1y2z",
    type: "genericNode",
    position: { x: 400, y: 0 },
    data: {},
  },
];

/** The canvas props PageComponent sets when the flow cannot be edited. */
function ReadOnlyCanvas({
  onSelectionChange,
}: {
  onSelectionChange: (params: OnSelectionChangeParams) => void;
}) {
  const [nodes, , onNodesChange] = useNodesState(initialNodes);
  const selection = getCanvasSelection({
    isPreviewActive: false,
    effectiveLocked: true,
    isBeingChanged: false,
  });
  return (
    <div style={{ width: 800, height: 600 }}>
      <ReactFlow
        nodes={nodes}
        edges={[]}
        nodeTypes={nodeTypes}
        onNodesChange={onNodesChange}
        onSelectionChange={onSelectionChange}
        nodesDraggable={false}
        nodesConnectable={false}
        nodesFocusable={false}
        edgesFocusable={false}
        elementsSelectable={selection.elementsSelectable}
        selectionKeyCode={selection.selectionKeyCode}
        defaultEdgeOptions={selection.defaultEdgeOptions}
        selectNodesOnDrag={false}
        deleteKeyCode={[]}
      />
    </div>
  );
}

describe("a read-only canvas", () => {
  it("lets the builder select one component to inspect", async () => {
    const onSelectionChange = jest.fn();
    render(
      <ReactFlowProvider>
        <ReadOnlyCanvas onSelectionChange={onSelectionChange} />
      </ReactFlowProvider>,
    );

    fireEvent.click(screen.getByTestId("rf__node-Parser-ab12c"));

    await waitFor(() =>
      expect(screen.getByTestId("rf__node-Parser-ab12c")).toHaveClass(
        "selected",
      ),
    );
    const last = onSelectionChange.mock.calls.at(-1)?.[0];
    expect(last?.nodes.map((node: Node) => node.id)).toEqual(["Parser-ab12c"]);

    fireEvent.click(screen.getByTestId("rf__node-ChatOutput-x1y2z"));

    await waitFor(() =>
      expect(
        onSelectionChange.mock.calls
          .at(-1)?.[0]
          .nodes.map((node: Node) => node.id),
      ).toEqual(["ChatOutput-x1y2z"]),
    );
  });

  it("keeps nodes from being dragged, connected, or focused", () => {
    render(
      <ReactFlowProvider>
        <ReadOnlyCanvas onSelectionChange={jest.fn()} />
      </ReactFlowProvider>,
    );

    const node = screen.getByTestId("rf__node-Parser-ab12c");
    expect(node).toHaveClass("selectable");
    expect(node).not.toHaveClass("draggable");
    expect(node).not.toHaveAttribute("tabindex");
  });
});

const sizedNodes: Node[] = [
  {
    id: "ChatInput-a1b2c",
    position: { x: 0, y: 0 },
    width: 100,
    height: 40,
    data: { label: "Chat Input" },
    handles: [
      {
        id: "out",
        type: "source",
        position: Position.Right,
        x: 100,
        y: 20,
        width: 1,
        height: 1,
      },
    ],
  },
  {
    id: "ChatOutput-d3e4f",
    position: { x: 300, y: 0 },
    width: 100,
    height: 40,
    data: { label: "Chat Output" },
    handles: [
      {
        id: "in",
        type: "target",
        position: Position.Left,
        x: 0,
        y: 20,
        width: 1,
        height: 1,
      },
    ],
  },
];

const connectingEdge: Edge = {
  id: "ChatInput-a1b2c-ChatOutput-d3e4f",
  source: "ChatInput-a1b2c",
  sourceHandle: "out",
  target: "ChatOutput-d3e4f",
  targetHandle: "in",
};

/** The canvas props PageComponent sets, for a flow whose lock can change. */
function CanvasWithEdge({ effectiveLocked }: { effectiveLocked: boolean }) {
  const [nodes, , onNodesChange] = useNodesState(sizedNodes);
  const [edges, , onEdgesChange] = useEdgesState([connectingEdge]);
  const selection = getCanvasSelection({
    isPreviewActive: false,
    effectiveLocked,
    isBeingChanged: false,
  });
  return (
    <div style={{ width: 800, height: 600 }}>
      <ReactFlow
        nodes={nodes}
        edges={edges}
        onNodesChange={onNodesChange}
        onEdgesChange={onEdgesChange}
        elementsSelectable={selection.elementsSelectable}
        selectionKeyCode={selection.selectionKeyCode}
        defaultEdgeOptions={selection.defaultEdgeOptions}
      />
    </div>
  );
}

describe("a canvas that was read-only", () => {
  // Every flow opens read-only until its permissions load, and a locked flow
  // can be unlocked in place. React Flow ignores a prop that turns undefined,
  // so the edge options from the read-only canvas must be replaced, not
  // dropped, or edges stay unselectable once the canvas can be edited.
  it("lets the builder select an edge once it can be edited", async () => {
    const { rerender } = render(
      <ReactFlowProvider>
        <CanvasWithEdge effectiveLocked />
      </ReactFlowProvider>,
    );
    const edgeTestId = `rf__edge-${connectingEdge.id}`;
    await waitFor(() => expect(screen.getByTestId(edgeTestId)).toBeTruthy());
    expect(screen.getByTestId(edgeTestId)).not.toHaveClass("selectable");

    rerender(
      <ReactFlowProvider>
        <CanvasWithEdge effectiveLocked={false} />
      </ReactFlowProvider>,
    );

    await waitFor(() =>
      expect(screen.getByTestId(edgeTestId)).toHaveClass("selectable"),
    );
    fireEvent.click(screen.getByTestId(edgeTestId));
    await waitFor(() =>
      expect(screen.getByTestId(edgeTestId)).toHaveClass("selected"),
    );
  });
});
