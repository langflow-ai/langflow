import { act, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import type { StoreApi, UseBoundStore } from "zustand";
import useFlowStore from "@/stores/flowStore";
import { useRunInspectionStore } from "@/stores/runInspectionStore";
import { useRunInspectionSync } from "../use-run-inspection-sync";

jest.mock("@/stores/flowStore", () => {
  const { create } = jest.requireActual("zustand");
  return {
    __esModule: true,
    default: create(() => ({
      isBuilding: false,
      inspectionPanelVisible: false,
    })),
  };
});

const mockFlowStore = useFlowStore as unknown as UseBoundStore<
  StoreApi<{ isBuilding: boolean; inspectionPanelVisible: boolean }>
>;

const RUN_A = "11111111-1111-4111-8111-111111111111";
const RUN_B = "22222222-2222-4222-8222-222222222222";

function Probe({ currentFlowId }: { currentFlowId: string }) {
  useRunInspectionSync(currentFlowId);
  const location = useLocation();
  return <output data-testid="search">{location.search}</output>;
}

function renderAt(url: string, currentFlowId = "flow-1") {
  return render(
    <MemoryRouter initialEntries={[url]}>
      <Routes>
        <Route
          path="/flow/:id"
          element={<Probe currentFlowId={currentFlowId} />}
        />
      </Routes>
    </MemoryRouter>,
  );
}

const search = () => screen.getByTestId("search").textContent;
const store = () => useRunInspectionStore.getState();

describe("useRunInspectionSync", () => {
  beforeEach(() => {
    mockFlowStore.setState({
      isBuilding: false,
      inspectionPanelVisible: false,
    });
    useRunInspectionStore.setState({
      flowId: null,
      selection: { mode: "latest" },
      liveRun: null,
      executionByComponent: {},
      panelTab: "parameters",
    });
  });

  it("pins the run from a link and opens the Run data tab", () => {
    renderAt(`/flow/flow-1?run=${RUN_A}`);

    expect(store().flowId).toBe("flow-1");
    expect(store().selection).toEqual({ mode: "pinned", runId: RUN_A });
    expect(store().panelTab).toBe("runData");
    expect(mockFlowStore.getState().inspectionPanelVisible).toBe(true);
    expect(search()).toBe(`?run=${RUN_A}`);
  });

  it("follows the latest run when the link has no run", () => {
    renderAt("/flow/flow-1");

    expect(store().selection).toEqual({ mode: "latest" });
    expect(store().panelTab).toBe("parameters");
    expect(mockFlowStore.getState().inspectionPanelVisible).toBe(false);
    expect(search()).toBe("");
  });

  it("drops a run parameter that is not a run ID", () => {
    renderAt("/flow/flow-1?run=not-a-run&keep=1");

    expect(store().selection).toEqual({ mode: "latest" });
    expect(search()).toBe("?keep=1");
  });

  it("writes a pinned run to the URL and removes it when cleared", () => {
    renderAt("/flow/flow-1?keep=1");

    act(() => store().pinRun(RUN_B));
    expect(search()).toBe(`?keep=1&run=${RUN_B}`);

    act(() => store().followLatest());
    expect(search()).toBe("?keep=1");
  });

  it("waits until the loaded flow matches the route", () => {
    renderAt(`/flow/flow-1?run=${RUN_A}`, "flow-0");

    expect(store().flowId).toBeNull();
    expect(store().selection).toEqual({ mode: "latest" });
  });

  it("marks the live run finished when the canvas stops building", () => {
    mockFlowStore.setState({ isBuilding: true });
    renderAt("/flow/flow-1");
    act(() => store().noteLiveRun("flow-1", RUN_A));
    expect(store().liveRun?.settledAt).toBeNull();

    act(() => mockFlowStore.setState({ isBuilding: false }));

    expect(store().liveRun?.settledAt).toEqual(expect.any(Number));
  });

  it("replaces a link-pinned run when the builder picks another run", () => {
    renderAt(`/flow/flow-1?run=${RUN_A}`);

    act(() => store().pinRun(RUN_B));

    expect(search()).toBe(`?run=${RUN_B}`);
    expect(store().selection).toEqual({ mode: "pinned", runId: RUN_B });
  });
});
