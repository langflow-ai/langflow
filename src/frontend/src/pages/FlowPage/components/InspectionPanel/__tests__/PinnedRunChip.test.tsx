import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type React from "react";
import { api } from "@/controllers/API/api";
import { useRunInspectionStore } from "@/stores/runInspectionStore";
import { useUtilityStore } from "@/stores/utilityStore";
import PinnedRunChip from "../components/RunData/PinnedRunChip";
import { formatRunTime } from "../components/RunData/run-data-utils";

jest.mock("@xyflow/react", () => ({
  Panel: ({ children }: React.PropsWithChildren) => <div>{children}</div>,
}));

jest.mock("@/controllers/API/api", () => ({
  api: { get: jest.fn() },
}));

jest.mock("@/components/common/genericIconComponent", () => ({
  __esModule: true,
  default: ({ name }: { name: string }) => <span data-icon={name} />,
}));

const mockGet = jest.mocked(api.get);
const RUN_A = "11111111-1111-4111-8111-111111111111";
const RUN_B = "22222222-2222-4222-8222-222222222222";

function renderChip() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <PinnedRunChip />
    </QueryClientProvider>,
  );
}

describe("PinnedRunChip", () => {
  beforeEach(() => {
    mockGet.mockReset();
    mockGet.mockResolvedValue({
      data: {
        runs: [
          {
            run_id: RUN_A,
            status: "ok",
            started_at: "2026-12-09T10:42:00Z",
            ended_at: "2026-12-09T10:42:01Z",
            latency_ms: 1000,
            session_id: null,
            component_ids: [],
            trigger_event_id: null,
          },
        ],
        next_before: null,
        next_before_run_id: null,
      },
    });
    useUtilityStore.setState({ nativeTracingEnabled: true });
    useRunInspectionStore.setState({
      flowId: "flow-1",
      selection: { mode: "latest" },
      liveRun: null,
      executionByComponent: {},
    });
  });

  it("shows nothing while the inspector follows the latest run", () => {
    renderChip();

    expect(screen.queryByTestId("pinned-run-chip")).toBeNull();
    expect(mockGet).not.toHaveBeenCalled();
  });

  it("names the pinned run by its start time", async () => {
    useRunInspectionStore.setState({
      selection: { mode: "pinned", runId: RUN_A },
    });

    renderChip();

    const time = formatRunTime("2026-12-09T10:42:00Z", "en");
    await waitFor(() =>
      expect(screen.getByTestId("pinned-run-chip")).toHaveTextContent(
        `Inspecting run from ${time}`,
      ),
    );
  });

  it("falls back to a short run ID when the run is not in the list", () => {
    useRunInspectionStore.setState({
      selection: { mode: "pinned", runId: RUN_B },
    });

    renderChip();

    expect(screen.getByTestId("pinned-run-chip")).toHaveTextContent(
      "Inspecting run 22222222",
    );
  });

  it("returns to the latest run when cleared", async () => {
    useRunInspectionStore.setState({
      selection: { mode: "pinned", runId: RUN_B },
    });
    const user = userEvent.setup();

    renderChip();
    await user.click(screen.getByTestId("pinned-run-chip-clear"));

    expect(useRunInspectionStore.getState().selection).toEqual({
      mode: "latest",
    });
    expect(screen.queryByTestId("pinned-run-chip")).toBeNull();
  });
});
