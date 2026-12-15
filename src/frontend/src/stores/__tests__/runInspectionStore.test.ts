import {
  isRunId,
  pinnedRunId,
  resolveSelectedRunId,
  useRunInspectionStore,
} from "../runInspectionStore";

const RUN_A = "11111111-1111-4111-8111-111111111111";
const RUN_B = "22222222-2222-4222-8222-222222222222";

function reset() {
  useRunInspectionStore.setState({
    flowId: null,
    selection: { mode: "latest" },
    liveRun: null,
    executionByComponent: {},
    panelTab: "parameters",
  });
}

describe("runInspectionStore", () => {
  beforeEach(reset);

  it("follows the live run in latest mode and the newest recorded run before it", () => {
    const store = useRunInspectionStore.getState();
    store.setFlow("flow-1");

    expect(resolveSelectedRunId(useRunInspectionStore.getState(), RUN_B)).toBe(
      RUN_B,
    );

    useRunInspectionStore.getState().noteLiveRun("flow-1", RUN_A);

    expect(resolveSelectedRunId(useRunInspectionStore.getState(), RUN_B)).toBe(
      RUN_A,
    );
  });

  it("keeps a pinned run when the canvas starts a new run", () => {
    const store = useRunInspectionStore.getState();
    store.setFlow("flow-1");
    store.pinRun(RUN_B);
    useRunInspectionStore.getState().noteLiveRun("flow-1", RUN_A);

    const state = useRunInspectionStore.getState();
    expect(pinnedRunId(state.selection)).toBe(RUN_B);
    expect(resolveSelectedRunId(state, RUN_A)).toBe(RUN_B);
  });

  it("returns to the latest run when the pin is cleared", () => {
    const store = useRunInspectionStore.getState();
    store.setFlow("flow-1");
    store.noteLiveRun("flow-1", RUN_A);
    store.pinRun(RUN_B);
    useRunInspectionStore.getState().followLatest();

    const state = useRunInspectionStore.getState();
    expect(state.selection).toEqual({ mode: "latest" });
    expect(resolveSelectedRunId(state, null)).toBe(RUN_A);
  });

  it("clears the selection and live run when the flow changes", () => {
    const store = useRunInspectionStore.getState();
    store.setFlow("flow-1");
    store.noteLiveRun("flow-1", RUN_A);
    store.pinRun(RUN_B);
    store.setExecution("Loop-1", 3);

    useRunInspectionStore.getState().setFlow("flow-2");

    const state = useRunInspectionStore.getState();
    expect(state.flowId).toBe("flow-2");
    expect(state.selection).toEqual({ mode: "latest" });
    expect(state.liveRun).toBeNull();
    expect(state.executionByComponent).toEqual({});
  });

  it("keeps the selection when the same flow is set again", () => {
    const store = useRunInspectionStore.getState();
    store.setFlow("flow-1");
    store.pinRun(RUN_B);
    useRunInspectionStore.getState().setFlow("flow-1");

    expect(pinnedRunId(useRunInspectionStore.getState().selection)).toBe(RUN_B);
  });

  it("ignores a live run reported for another flow", () => {
    const store = useRunInspectionStore.getState();
    store.setFlow("flow-1");
    store.noteLiveRun("flow-2", RUN_A);

    expect(useRunInspectionStore.getState().liveRun).toBeNull();
  });

  it("marks the live run settled once and running again when it resumes", () => {
    const store = useRunInspectionStore.getState();
    store.setFlow("flow-1");
    store.noteLiveRun("flow-1", RUN_A);
    useRunInspectionStore.getState().settleLiveRun(1000);
    useRunInspectionStore.getState().settleLiveRun(2000);

    expect(useRunInspectionStore.getState().liveRun).toEqual({
      runId: RUN_A,
      settledAt: 1000,
    });

    useRunInspectionStore.getState().noteLiveRun("flow-1", RUN_A);

    expect(useRunInspectionStore.getState().liveRun).toEqual({
      runId: RUN_A,
      settledAt: null,
    });
  });

  it("resets build numbers when the shown run changes", () => {
    const store = useRunInspectionStore.getState();
    store.setFlow("flow-1");
    store.setExecution("Loop-1", 4);
    useRunInspectionStore.getState().noteLiveRun("flow-1", RUN_A);
    expect(useRunInspectionStore.getState().executionByComponent).toEqual({});

    useRunInspectionStore.getState().setExecution("Loop-1", 2);
    useRunInspectionStore.getState().pinRun(RUN_B);
    expect(useRunInspectionStore.getState().executionByComponent).toEqual({});
  });

  it("keeps build numbers per component", () => {
    const store = useRunInspectionStore.getState();
    store.setExecution("Loop-1", 2);
    useRunInspectionStore.getState().setExecution("Parser-2", 5);

    expect(useRunInspectionStore.getState().executionByComponent).toEqual({
      "Loop-1": 2,
      "Parser-2": 5,
    });
  });

  it("accepts only UUIDs as run IDs", () => {
    expect(isRunId(RUN_A)).toBe(true);
    expect(isRunId("not-a-run")).toBe(false);
    expect(isRunId("")).toBe(false);
    expect(isRunId(null)).toBe(false);
  });
});
