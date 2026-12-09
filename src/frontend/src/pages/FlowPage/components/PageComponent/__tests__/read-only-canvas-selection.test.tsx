import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import {
  type Node,
  type OnSelectionChangeParams,
  ReactFlow,
  ReactFlowProvider,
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
