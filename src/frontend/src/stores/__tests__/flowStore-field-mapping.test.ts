jest.mock("../../i18n", () => ({
  __esModule: true,
  default: { t: jest.fn((key: string) => key) },
}));

jest.mock("../alertStore", () => ({
  __esModule: true,
  default: {
    getState: () => ({
      setErrorData: jest.fn(),
      setSuccessData: jest.fn(),
      setNoticeData: jest.fn(),
    }),
  },
}));

jest.mock("../flowsManagerStore", () => ({
  __esModule: true,
  default: {
    getState: () => ({
      currentFlowId: "flow-1",
      setCurrentFlow: jest.fn(),
      takeSnapshot: jest.fn(),
    }),
  },
}));

jest.mock("../darkStore", () => ({
  useDarkStore: { getState: () => ({ dark: false }) },
}));

jest.mock("../tweaksStore", () => ({
  useTweaksStore: { getState: () => ({ initialSetup: jest.fn() }) },
}));

jest.mock("@/CustomNodes/helpers/check-code-validity", () => ({
  ...jest.requireActual("@/CustomNodes/helpers/check-code-validity"),
  checkCodeValidity: jest.fn(() => null),
}));

import { act } from "@testing-library/react";
import {
  connectionTo,
  mappedEdge,
  SOURCE_ID,
  sourceNode,
  TARGET_ID,
  targetNode,
} from "@/utils/__tests__/field-mapping-fixtures";
import { createFieldMapping } from "@/utils/field-mapping";
import { useFieldMappingStore } from "../fieldMappingStore";
import useFlowStore from "../flowStore";

beforeEach(() => {
  useFlowStore.setState({
    nodes: [sourceNode(), targetNode()],
    edges: [],
    currentFlow: undefined,
  });
  useFieldMappingStore.setState({ request: null });
});

describe("onConnect", () => {
  it("opens the field picker instead of adding an edge that needs a field", () => {
    const connection = connectionTo("to_number");

    act(() => useFlowStore.getState().onConnect(connection));

    expect(useFlowStore.getState().edges).toEqual([]);
    expect(useFieldMappingStore.getState().request).toEqual({
      mode: "create",
      connection,
    });
  });

  it("adds the edge with the chosen field", () => {
    const mapping = createFieldMapping(["payload", "data", "from"]);

    act(() =>
      useFlowStore.getState().onConnect(connectionTo("to_number"), mapping),
    );

    const [edge] = useFlowStore.getState().edges;
    expect(edge).toMatchObject({ source: SOURCE_ID, target: TARGET_ID });
    expect(edge.data?.fieldMapping).toEqual(mapping);
    expect(edge.data?.targetHandle).toMatchObject({ fieldName: "to_number" });
    expect(useFieldMappingStore.getState().request).toBeNull();
  });

  it("adds an edge that passes the whole output without asking", () => {
    act(() => useFlowStore.getState().onConnect(connectionTo("payload")));

    const [edge] = useFlowStore.getState().edges;
    expect(edge.data).not.toHaveProperty("fieldMapping");
    expect(useFieldMappingStore.getState().request).toBeNull();
  });
});

describe("paste", () => {
  it("keeps the field mapping of a copied edge", () => {
    const edge = mappedEdge("to_number");
    // A Webhook is a trigger, which a paste never copies, so the copied
    // source is an API Request with the same output.
    const source = sourceNode();
    const apiRequest = {
      ...source,
      data: { ...source.data, type: "APIRequest" },
    } as typeof source;

    act(() =>
      useFlowStore
        .getState()
        .paste(
          { nodes: [apiRequest, targetNode()], edges: [edge] },
          { x: 0, y: 0, paneX: 1, paneY: 1 },
        ),
    );

    const pasted = useFlowStore
      .getState()
      .edges.find((candidate) => candidate.source !== SOURCE_ID);
    expect(pasted).toBeDefined();
    expect(pasted?.target).not.toBe(TARGET_ID);
    expect(pasted?.data?.targetHandle).toMatchObject({
      fieldName: "to_number",
      id: pasted?.target,
    });
    // Paste rewrites the copied edge's data in place, so compare against a
    // fixed value rather than the edge passed in.
    expect(pasted?.data?.fieldMapping).toEqual({
      version: 1,
      path: ["payload", "data", "from"],
      onMissing: "error",
    });
  });
});
