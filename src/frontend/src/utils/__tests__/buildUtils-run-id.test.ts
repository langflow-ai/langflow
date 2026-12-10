import { useRunInspectionStore } from "@/stores/runInspectionStore";

const mockUpdateVerticesBuild = jest.fn();
const mockFlowState: Record<string, unknown> = {};

jest.mock("@/stores/flowStore", () => ({
  __esModule: true,
  default: { getState: () => mockFlowState },
}));

jest.mock("@/controllers/API", () => ({
  getVerticesOrder: jest.fn(),
  postBuildVertex: jest.fn(),
}));

jest.mock("../../i18n", () => ({
  default: { t: jest.fn((key: string) => key) },
}));

import { onEvent } from "../buildUtils";

describe("onEvent: vertices_sorted run ID", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    Object.assign(mockFlowState, {
      updateBuildStatus: jest.fn(),
      updateVerticesBuild: mockUpdateVerticesBuild,
      currentFlow: { id: "flow-1" },
      playgroundPage: false,
    });
    useRunInspectionStore.setState({
      flowId: "flow-1",
      selection: { mode: "latest" },
      liveRun: null,
      executionByComponent: {},
    });
  });

  it("stores the run ID the server records the run under", async () => {
    await onEvent(
      "vertices_sorted",
      { ids: ["n1"], to_run: ["n1"], run_id: "run-1" },
      [],
      {},
    );

    expect(mockUpdateVerticesBuild).toHaveBeenCalledWith(
      expect.objectContaining({ verticesIds: ["n1"], runId: "run-1" }),
    );
    expect(useRunInspectionStore.getState().liveRun).toEqual({
      runId: "run-1",
      settledAt: null,
    });
  });

  it("leaves the run ID unset when an older server sends none", async () => {
    await onEvent("vertices_sorted", { ids: ["n1"], to_run: ["n1"] }, [], {});

    expect(mockUpdateVerticesBuild).toHaveBeenCalledWith(
      expect.objectContaining({ runId: undefined }),
    );
    expect(useRunInspectionStore.getState().liveRun).toBeNull();
  });

  it("ignores runs started from the playground page", async () => {
    mockFlowState.playgroundPage = true;

    await onEvent(
      "vertices_sorted",
      { ids: ["n1"], to_run: ["n1"], run_id: "run-2" },
      [],
      {},
    );

    expect(useRunInspectionStore.getState().liveRun).toBeNull();
  });
});
