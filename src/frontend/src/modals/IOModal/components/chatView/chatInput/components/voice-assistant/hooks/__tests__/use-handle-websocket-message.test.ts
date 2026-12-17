import { act, renderHook } from "@testing-library/react";
import { BuildStatus } from "@/constants/enums";
import {
  useHandleWebsocketMessage,
  useVoiceBuildStatus,
} from "../use-handle-websocket-message";

const mockFlowState = {
  currentFlow: { id: "voice" },
  buildingFlowId: null as string | null,
  setIsBuilding: jest.fn(),
  flowBuildStatus: {} as Record<string, { status: BuildStatus }>,
  updateBuildStatus: jest.fn(),
  updateEdgesRunningByNodes: jest.fn(),
  addDataToFlowPool: jest.fn(),
  clearEdgesRunningByNodes: jest.fn(),
};

jest.mock("@/stores/flowStore", () => ({ getState: () => mockFlowState }));

describe("voice build status", () => {
  const state = mockFlowState;
  beforeEach(() => {
    jest.clearAllMocks();
    state.currentFlow.id = "voice";
    state.buildingFlowId = null;
    state.flowBuildStatus = {};
  });

  function openTurn() {
    const { result } = renderHook(() => useVoiceBuildStatus("voice"));
    const send = (event: string, data: object = {}) =>
      act(() => {
        receive(
          { type: "flow.build.progress", data: { event, data } },
          result.current.onBuildEvent,
        );
      });
    const disconnect = () => act(() => result.current.finishBuild());
    send("build_start");
    send("build_start", { id: "node" });
    return { send, disconnect };
  }

  it.each([true, false])("stores the emitted result with valid=%s", (valid) => {
    const { send, disconnect } = openTurn();
    const build_data = { id: "node", valid, data: { results: {} } };
    send("end_vertex", { build_data });
    send("end");
    disconnect();

    expect(state.setIsBuilding.mock.calls).toEqual([[true], [false]]);
    expect(state.updateBuildStatus.mock.calls).toEqual([
      [["node"], BuildStatus.BUILDING],
      [["node"], valid ? BuildStatus.BUILT : BuildStatus.ERROR],
    ]);
    expect(state.addDataToFlowPool).toHaveBeenCalledWith(build_data, "node");
    expect(state.clearEdgesRunningByNodes).toHaveBeenCalledTimes(1);
  });

  it("leaves a node inactive when the socket closes before its result", () => {
    const { disconnect } = openTurn();
    disconnect();
    expect(state.setIsBuilding.mock.calls).toEqual([[true], [false]]);
    expect(state.updateBuildStatus.mock.calls).toEqual([
      [["node"], BuildStatus.BUILDING],
      [["node"], BuildStatus.INACTIVE],
    ]);
    expect(state.addDataToFlowPool).not.toHaveBeenCalled();
    expect(state.clearEdgesRunningByNodes).toHaveBeenCalledTimes(1);
  });

  it("finishes a tool on build_end without waiting for the next node", () => {
    const { send } = openTurn();
    send("build_end", { id: "node" });
    expect(state.updateBuildStatus).toHaveBeenLastCalledWith(
      ["node"],
      BuildStatus.BUILT,
    );
    expect(state.updateEdgesRunningByNodes).toHaveBeenLastCalledWith(
      ["node"],
      false,
    );
    send("end");
    expect(state.updateBuildStatus).toHaveBeenCalledTimes(2);
  });

  it("does not overwrite a tool error with build_end", () => {
    const { send } = openTurn();
    state.flowBuildStatus.node = { status: BuildStatus.ERROR };
    send("build_end", { id: "node" });
    send("end");
    expect(state.updateBuildStatus).toHaveBeenCalledTimes(1);
    expect(state.updateEdgesRunningByNodes).toHaveBeenLastCalledWith(
      ["node"],
      false,
    );
  });

  it("preserves completed nodes when a parallel node is interrupted", () => {
    const { send, disconnect } = openTurn();
    send("build_start", { id: "other" });
    send("end_vertex", { build_data: { id: "node", valid: true } });
    disconnect();
    expect(state.updateBuildStatus).toHaveBeenLastCalledWith(
      ["other"],
      BuildStatus.INACTIVE,
    );
  });

  it("uses the error source without marking the node as built", () => {
    const { send } = openTurn();
    send("error", { properties: { source: { id: "node" } } });
    expect(state.updateBuildStatus).toHaveBeenLastCalledWith(
      ["node"],
      BuildStatus.ERROR,
    );
    expect(state.setIsBuilding).toHaveBeenLastCalledWith(false);
  });

  it.each(["another flow", "a canvas build"])(
    "leaves %s alone on disconnect",
    (replacement) => {
      const { disconnect } = openTurn();
      if (replacement === "another flow") state.currentFlow.id = "other";
      else state.buildingFlowId = "voice";
      disconnect();
      expect(state.setIsBuilding.mock.calls).toEqual([[true]]);
      expect(state.clearEdgesRunningByNodes).not.toHaveBeenCalled();
    },
  );
});

function receive(
  payload: object,
  onBuildEvent: ReturnType<
    typeof useVoiceBuildStatus
  >["onBuildEvent"] = jest.fn(),
) {
  const setStatus = jest.fn();
  const showPlaybackError = jest.fn();
  const showKeyError = jest.fn();
  const interrupt = jest.fn();

  useHandleWebsocketMessage(
    new MessageEvent("message", { data: JSON.stringify(payload) }),
    interrupt,
    { current: null },
    { current: [] },
    { current: false },
    jest.fn(),
    onBuildEvent,
    jest.fn(),
    setStatus,
    {},
    showPlaybackError,
    showKeyError,
  );

  return {
    setStatus,
    onBuildEvent,
    showPlaybackError,
    showKeyError,
    interrupt,
  };
}

function receiveError(payload: object) {
  return receive({ type: "error", ...payload });
}

describe("voice WebSocket errors", () => {
  it("shows a speech failure without changing the build or reporting a key error", () => {
    const message = "OpenAI speech generation failed.";
    const { showPlaybackError, showKeyError, onBuildEvent } = receiveError({
      code: "speech_generation_failed",
      error: { message },
    });

    expect(showPlaybackError).toHaveBeenCalledWith(message);
    expect(showKeyError).not.toHaveBeenCalled();
    expect(onBuildEvent).not.toHaveBeenCalled();
  });

  it("keeps the API key alert separate from playback", () => {
    const { showKeyError, showPlaybackError } = receiveError({
      error: { message: "Invalid API key" },
    });
    expect(showKeyError).toHaveBeenCalledTimes(1);
    expect(showPlaybackError).not.toHaveBeenCalled();
  });

  it("interrupts playback when there is no active response", () => {
    const { interrupt, showPlaybackError } = receiveError({
      error: { message: "Cancellation failed: no active response found" },
    });
    expect(interrupt).toHaveBeenCalledTimes(1);
    expect(showPlaybackError).not.toHaveBeenCalled();
  });

  it.each([{ message: "Connection lost" }, "Connection lost"])(
    "uses the readable message for %j",
    (error) => {
      expect(receiveError({ error }).setStatus).toHaveBeenCalledWith(
        "Error: Connection lost",
      );
    },
  );

  it.each([null, {}, { message: 123 }])(
    "handles malformed errors like %j",
    (error) => {
      const { showPlaybackError, setStatus } = receiveError({ error });
      expect(showPlaybackError).not.toHaveBeenCalled();
      expect(setStatus).toHaveBeenCalledWith("Error: Connection error");
    },
  );
});
