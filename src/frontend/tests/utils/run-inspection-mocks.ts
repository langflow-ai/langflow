import type { Page, Route } from "@playwright/test";

// ---------------------------------------------------------------------------
// Fake of the run inspection API for E2E tests.
//
// The test stack starts the backend with LANGFLOW_DEACTIVATE_TRACING=true, so
// it records no runs. These mocks stand in for the two read routes and turn
// `native_tracing_enabled` on in /config. The shapes follow
// `services/tracing/inspection.py`; the backend tests cover the real routes.
// ---------------------------------------------------------------------------

export type MockRunStatus = "ok" | "error" | "unset";

export type MockRun = {
  run_id: string;
  status: MockRunStatus;
  started_at: string;
  ended_at: string;
  latency_ms: number;
  session_id: string | null;
  component_ids: string[];
  trigger_event_id: string | null;
};

/** One build's recorded values. Annotations default to none. */
export type MockExecution = {
  inputs: Record<string, unknown>;
  outputs: Record<string, unknown>;
  status?: MockRunStatus;
};

export type RunInspectionMockOptions = {
  /** Newest first, as the server orders them. */
  runs: MockRun[];
  /**
   * What each component recorded, by run ID, then by component type: the
   * part of the vertex ID before its last `-`, such as `ChatOutput`. Canvas
   * vertex IDs end in a random suffix, so specs cannot know them ahead.
   */
  records: Record<string, Record<string, MockExecution>>;
  /** Merged into the real /config response, after `native_tracing_enabled`. */
  config?: Record<string, unknown>;
};

export type RunInspectionMockServer = {
  /** `runId componentId` of every record request, in order. */
  recordRequests: string[];
};

export function buildMockRun(
  overrides: Partial<MockRun> & Pick<MockRun, "run_id" | "started_at">,
): MockRun {
  return {
    status: "ok",
    ended_at: overrides.started_at,
    latency_ms: 120,
    session_id: null,
    component_ids: [],
    trigger_event_id: null,
    ...overrides,
  };
}

const componentTypeOf = (componentId: string) =>
  componentId.replace(/-[^-]+$/, "");

export async function installRunInspectionMocks(
  page: Page,
  options: RunInspectionMockOptions,
): Promise<RunInspectionMockServer> {
  const server: RunInspectionMockServer = { recordRequests: [] };
  const runsById = new Map(options.runs.map((run) => [run.run_id, run]));

  // The real config route answers with everything else the app needs.
  await page.route(/\/api\/v1\/config\/?(\?.*)?$/, async (route: Route) => {
    const response = await route.fetch();
    const json = await response.json();
    await route.fulfill({
      response,
      json: { ...json, native_tracing_enabled: true, ...options.config },
    });
  });

  await page.route(
    /\/api\/v1\/monitor\/runs(\/[^?]*)?(\?.*)?$/,
    async (route: Route) => {
      const request = route.request();
      const url = new URL(request.url());
      if (request.method() !== "GET") {
        await route.fulfill({ status: 405, json: { detail: "Not allowed" } });
        return;
      }
      const flowId = url.searchParams.get("flow_id") ?? "";
      const path = url.pathname.replace(/^.*\/api\/v1\/monitor\/runs/, "");
      const segments = path.split("/").filter(Boolean).map(decodeURIComponent);

      if (segments.length === 0) {
        await route.fulfill({
          json: {
            runs: options.runs,
            next_before: null,
            next_before_run_id: null,
          },
        });
        return;
      }

      const [runId, , componentId] = segments;
      server.recordRequests.push(`${runId} ${componentId}`);
      const run = runsById.get(runId);
      const base = {
        run_id: runId,
        flow_id: flowId,
        component_id: componentId,
      };
      if (!run) {
        await route.fulfill({
          json: {
            ...base,
            run: null,
            state: "run_not_found",
            resolved_by: null,
            execution_count: 0,
            executions: [],
          },
        });
        return;
      }
      const runInfo = {
        status: run.status,
        started_at: run.started_at,
        ended_at: run.ended_at,
      };
      const recorded =
        options.records[runId]?.[componentTypeOf(componentId)] ?? null;
      if (!recorded) {
        await route.fulfill({
          json: {
            ...base,
            run: runInfo,
            state: "not_executed",
            resolved_by: null,
            execution_count: 0,
            executions: [],
          },
        });
        return;
      }
      await route.fulfill({
        json: {
          ...base,
          run: runInfo,
          state: "recorded",
          resolved_by: "attribute",
          execution_count: 1,
          executions: [
            {
              execution: 1,
              status: recorded.status ?? "ok",
              started_at: run.started_at,
              ended_at: run.ended_at,
              latency_ms: 40,
              error: { value: null, annotations: [] },
              inputs: { value: recorded.inputs, annotations: [] },
              outputs: { value: recorded.outputs, annotations: [] },
              outputs_recorded: true,
              logs: { value: {}, annotations: [] },
            },
          ],
        },
      });
    },
  );

  return server;
}
