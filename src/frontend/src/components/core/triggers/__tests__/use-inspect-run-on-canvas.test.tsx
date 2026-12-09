import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { useInspectRunOnCanvas } from "../hooks/use-inspect-run-on-canvas";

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
      <button type="button" onClick={() => inspectRun(flowId, RUN)}>
        inspect
      </button>
    </>
  );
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
});
