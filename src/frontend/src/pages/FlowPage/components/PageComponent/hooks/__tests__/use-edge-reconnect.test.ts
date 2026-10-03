jest.mock("@/i18n", () => ({
  __esModule: true,
  default: { t: jest.fn((key: string) => key) },
}));

jest.mock("@/stores/alertStore", () => ({
  __esModule: true,
  default: {
    getState: () => ({
      setErrorData: jest.fn(),
      setSuccessData: jest.fn(),
      setNoticeData: jest.fn(),
    }),
  },
}));

jest.mock("@/stores/flowsManagerStore", () => ({
  __esModule: true,
  default: {
    getState: () => ({
      currentFlowId: "flow-1",
      setCurrentFlow: jest.fn(),
      takeSnapshot: jest.fn(),
    }),
  },
}));

jest.mock("@/stores/darkStore", () => ({
  useDarkStore: { getState: () => ({ dark: false }) },
}));

jest.mock("@/stores/tweaksStore", () => ({
  useTweaksStore: { getState: () => ({ initialSetup: jest.fn() }) },
}));

import { act, renderHook } from "@testing-library/react";
import type { Connection } from "@xyflow/react";
import { useFieldMappingStore } from "@/stores/fieldMappingStore";
import useFlowStore from "@/stores/flowStore";
import type { AllNodeType, EdgeType } from "@/types/flow";
import {
  connectionTo,
  mappedEdge,
  SOURCE_HANDLE,
  SOURCE_ID,
  sourceNode,
  TARGET_ID,
  targetNode,
} from "@/utils/__tests__/field-mapping-fixtures";
import { scapedJSONStringfy } from "@/utils/reactflowUtils";
import { useEdgeReconnect } from "../use-edge-reconnect";

const OTHER_SOURCE_ID = "ApiRequest-def";

/** A second component with the same Data output as the Webhook. */
const otherSourceNode = (): AllNodeType => {
  const node = sourceNode();
  return {
    ...node,
    id: OTHER_SOURCE_ID,
    data: { ...node.data, id: OTHER_SOURCE_ID },
  } as AllNodeType;
};

const fromOtherSource = (connection: Connection): Connection => ({
  ...connection,
  source: OTHER_SOURCE_ID,
  sourceHandle: scapedJSONStringfy({ ...SOURCE_HANDLE, id: OTHER_SOURCE_ID }),
});

/**
 * Mounts the handlers on a blank canvas, then adds the components and edges,
 * the way a flow built from scratch gets them.
 */
function mountThenBuild(nodes: AllNodeType[], edges: EdgeType[]) {
  const { result } = renderHook(() => useEdgeReconnect());
  act(() => useFlowStore.setState({ nodes, edges }));
  return result;
}

/** Drags an end of `edge` and drops it on `connection`. */
function dragEdge(
  handlers: ReturnType<typeof useEdgeReconnect>,
  edge: EdgeType,
  connection: Connection,
) {
  act(() => {
    handlers.onReconnectStart();
    handlers.onReconnect(edge, connection);
    handlers.onReconnectEnd(null, edge);
  });
}

beforeEach(() => {
  useFlowStore.setState({ nodes: [], edges: [], currentFlow: undefined });
  useFieldMappingStore.setState({ request: null });
});

describe("useEdgeReconnect", () => {
  it("keeps the mapping when the target end moves to another input added after mount", () => {
    const edge = mappedEdge("to_number");
    const result = mountThenBuild([sourceNode(), targetNode()], [edge]);

    dragEdge(result.current, edge, connectionTo("retries"));

    const edges = useFlowStore.getState().edges;
    expect(edges).toHaveLength(1);
    expect(edges[0].id).toMatch(/^e-[0-9A-Za-z]{21}$/);
    expect(edges[0]).toMatchObject({ source: SOURCE_ID, target: TARGET_ID });
    expect(edges[0].data?.targetHandle).toMatchObject({ fieldName: "retries" });
    expect(edges[0].data?.fieldMapping).toEqual({
      version: 1,
      path: ["payload", "data", "from"],
      onMissing: "error",
    });
    expect(useFieldMappingStore.getState().request).toBeNull();
  });

  it("opens the picker and keeps the old edge when the new input needs a field", () => {
    const edge = mappedEdge("payload", null);
    const result = mountThenBuild([sourceNode(), targetNode()], [edge]);
    const connection = connectionTo("to_number");

    dragEdge(result.current, edge, connection);

    expect(useFieldMappingStore.getState().request).toEqual({
      mode: "create",
      connection,
      replaceEdgeId: edge.id,
    });
    expect(useFlowStore.getState().edges).toEqual([edge]);
  });

  it("lets the source end move onto the input the edge already feeds", () => {
    const edge = mappedEdge("to_number");
    const result = mountThenBuild(
      [sourceNode(), otherSourceNode(), targetNode()],
      [edge],
    );
    const connection = fromOtherSource(connectionTo("to_number"));

    dragEdge(result.current, edge, connection);

    // The path belonged to the old output, so the picker asks again.
    expect(useFieldMappingStore.getState().request).toEqual({
      mode: "create",
      connection,
      replaceEdgeId: edge.id,
    });
    expect(useFlowStore.getState().edges).toEqual([edge]);
  });

  it("refuses an input that another edge already feeds", () => {
    const edge = mappedEdge("to_number");
    const occupant = mappedEdge("retries", null, "occupant");
    const result = mountThenBuild(
      [sourceNode(), otherSourceNode(), targetNode()],
      [edge, { ...occupant, ...fromOtherSource(connectionTo("retries")) }],
    );

    dragEdge(result.current, edge, connectionTo("retries"));

    expect(useFlowStore.getState().edges.map(({ id }) => id)).toEqual([
      "occupant",
    ]);
    expect(useFieldMappingStore.getState().request).toBeNull();
  });

  it("removes an edge dropped on an input that can't take it", () => {
    const edge = mappedEdge("to_number");
    const result = mountThenBuild([sourceNode(), targetNode()], [edge]);

    dragEdge(result.current, edge, connectionTo("api_key"));

    expect(useFlowStore.getState().edges).toEqual([]);
    expect(useFieldMappingStore.getState().request).toBeNull();
  });
});
