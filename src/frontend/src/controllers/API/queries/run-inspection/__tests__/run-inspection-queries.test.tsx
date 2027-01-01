import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { api } from "@/controllers/API/api";
import type { ComponentRunRecord, RunListResponse, RunSummary } from "../types";
import { useGetComponentRunRecordQuery } from "../use-get-component-run-record";
import { useGetFlowRunsQuery } from "../use-get-flow-runs";

jest.mock("@/controllers/API/api", () => ({
  api: { get: jest.fn() },
}));

const mockGet = jest.mocked(api.get);

const wrapper = () => {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
};

const run = (runId: string, startedAt: string): RunSummary => ({
  run_id: runId,
  status: "ok",
  started_at: startedAt,
  ended_at: startedAt,
  latency_ms: 12,
  session_id: null,
  component_ids: [],
  trigger_event_id: null,
});

describe("useGetFlowRunsQuery", () => {
  beforeEach(() => mockGet.mockReset());

  it("pages on start time and run ID and flattens the runs", async () => {
    const first: RunListResponse = {
      runs: [run("run-2", "2026-12-09T10:00:02Z")],
      next_before: "2026-12-09T10:00:02Z",
      next_before_run_id: "run-2",
    };
    const second: RunListResponse = {
      runs: [run("run-1", "2026-12-09T10:00:01Z")],
      next_before: null,
      next_before_run_id: null,
    };
    mockGet
      .mockResolvedValueOnce({ data: first })
      .mockResolvedValueOnce({ data: second });

    const { result } = renderHook(
      () => useGetFlowRunsQuery({ flowId: "flow-1", limit: 1 }),
      { wrapper: wrapper() },
    );

    await waitFor(() => expect(result.current.runs).toHaveLength(1));
    expect(mockGet).toHaveBeenLastCalledWith(
      expect.stringMatching(/\/monitor\/runs$/),
      { params: { flow_id: "flow-1", limit: 1 } },
    );
    expect(result.current.hasNextPage).toBe(true);

    await act(async () => {
      await result.current.fetchNextPage();
    });

    await waitFor(() => expect(result.current.runs).toHaveLength(2));
    expect(mockGet).toHaveBeenLastCalledWith(
      expect.stringMatching(/\/monitor\/runs$/),
      {
        params: {
          flow_id: "flow-1",
          limit: 1,
          before: "2026-12-09T10:00:02Z",
          before_run_id: "run-2",
        },
      },
    );
    expect(result.current.runs.map((item) => item.run_id)).toEqual([
      "run-2",
      "run-1",
    ]);
    expect(result.current.hasNextPage).toBe(false);
  });

  it("does not ask for runs without a flow or when turned off", () => {
    renderHook(() => useGetFlowRunsQuery({ flowId: null }), {
      wrapper: wrapper(),
    });
    renderHook(
      () => useGetFlowRunsQuery({ flowId: "flow-1", enabled: false }),
      {
        wrapper: wrapper(),
      },
    );

    expect(mockGet).not.toHaveBeenCalled();
  });
});

describe("useGetComponentRunRecordQuery", () => {
  beforeEach(() => mockGet.mockReset());

  it("asks for one build of one component in one run", async () => {
    const record: ComponentRunRecord = {
      run_id: "run-1",
      flow_id: "flow-1",
      component_id: "Parser-ab/12",
      run: { status: "ok", started_at: null, ended_at: null },
      state: "recorded",
      resolved_by: "attribute",
      execution_count: 2,
      executions: [],
    };
    mockGet.mockResolvedValue({ data: record });

    const { result } = renderHook(
      () =>
        useGetComponentRunRecordQuery({
          flowId: "flow-1",
          runId: "run-1",
          componentId: "Parser-ab/12",
          execution: 2,
        }),
      { wrapper: wrapper() },
    );

    await waitFor(() => expect(result.current.data).toEqual(record));
    expect(mockGet).toHaveBeenCalledWith(
      expect.stringMatching(
        /\/monitor\/runs\/run-1\/components\/Parser-ab%2F12$/,
      ),
      { params: { flow_id: "flow-1", execution: 2 } },
    );
  });

  it("waits for a run and respects a caller that turns it off", () => {
    renderHook(
      () =>
        useGetComponentRunRecordQuery({
          flowId: "flow-1",
          runId: null,
          componentId: "Parser-1",
          execution: 1,
        }),
      { wrapper: wrapper() },
    );
    renderHook(
      () =>
        useGetComponentRunRecordQuery(
          {
            flowId: "flow-1",
            runId: "run-1",
            componentId: "Parser-1",
            execution: 1,
          },
          { enabled: false },
        ),
      { wrapper: wrapper() },
    );

    expect(mockGet).not.toHaveBeenCalled();
  });
});
