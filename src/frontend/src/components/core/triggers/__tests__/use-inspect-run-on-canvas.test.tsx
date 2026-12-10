import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import type { StoreApi, UseBoundStore } from "zustand";
import { useRunInspectionSync } from "@/pages/FlowPage/hooks/use-run-inspection-sync";
import useFlowStore from "@/stores/flowStore";
import { useRunInspectionStore } from "@/stores/runInspectionStore";
import { useInspectRunOnCanvas } from "../hooks/use-inspect-run-on-canvas";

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

const RUN = "11111111-1111-4111-8111-111111111111";

function Opener({ flowId }: { flowId: string }) {
  const inspectRun = useInspectRunOnCanvas();
  const location = useLocation();
  return (
    <>
      <output data-testid="location">
        {location.pathname}
        {location.search}
      </output>
      <output data-testid="location-key">{location.key}</output>
      <button type="button" onClick={() => inspectRun(flowId, RUN)}>
        inspect
      </button>
    </>
  );
}

/** The trigger's canvas: the flow page keeps `?run=` and the store in step. */
function OnCanvas({ flowId }: { flowId: string }) {
  useRunInspectionSync(flowId);
  return <Opener flowId={flowId} />;
}

function renderAt(url: string, flowId = "flow-1") {
  const opener = <Opener flowId={flowId} />;
  return render(
    <MemoryRouter initialEntries={[url]}>
      <Routes>
        <Route path="/settings/triggers" element={opener} />
        <Route path="/flow/:id" element={opener} />
        <Route path="/flow/:id/folder/:folderId" element={opener} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("useInspectRunOnCanvas", () => {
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

  it("opens the trigger's flow with the run pinned", async () => {
    renderAt("/settings/triggers");

    await userEvent.click(screen.getByRole("button", { name: "inspect" }));

    expect(screen.getByTestId("location").textContent).toBe(
      `/flow/flow-1?run=${RUN}`,
    );
  });

  it("changes only the query on the flow that is open", async () => {
    renderAt("/flow/flow-1/folder/project-1?keep=1");

    await userEvent.click(screen.getByRole("button", { name: "inspect" }));

    expect(screen.getByTestId("location").textContent).toBe(
      `/flow/flow-1/folder/project-1?keep=1&run=${RUN}`,
    );
  });

  it("leaves another flow for the trigger's flow", async () => {
    renderAt("/flow/flow-2?keep=1");

    await userEvent.click(screen.getByRole("button", { name: "inspect" }));

    expect(screen.getByTestId("location").textContent).toBe(
      `/flow/flow-1?run=${RUN}`,
    );
  });

  it("shows Run data again for the run already pinned, without navigating", async () => {
    render(
      <MemoryRouter initialEntries={[`/flow/flow-1?run=${RUN}`]}>
        <Routes>
          <Route path="/flow/:id" element={<OnCanvas flowId="flow-1" />} />
        </Routes>
      </MemoryRouter>,
    );
    expect(useRunInspectionStore.getState().panelTab).toBe("runData");
    // The builder moves to Parameters and closes the panel.
    act(() => {
      useRunInspectionStore.getState().setPanelTab("parameters");
      mockFlowStore.setState({ inspectionPanelVisible: false });
    });
    const key = screen.getByTestId("location-key").textContent;

    await userEvent.click(screen.getByRole("button", { name: "inspect" }));

    expect(useRunInspectionStore.getState().panelTab).toBe("runData");
    expect(mockFlowStore.getState().inspectionPanelVisible).toBe(true);
    expect(useRunInspectionStore.getState().selection).toEqual({
      mode: "pinned",
      runId: RUN,
    });
    // No navigation: the flow page's leave guard never sees one.
    expect(screen.getByTestId("location-key").textContent).toBe(key);
    expect(screen.getByTestId("location").textContent).toBe(
      `/flow/flow-1?run=${RUN}`,
    );
  });
});
