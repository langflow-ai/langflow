import type { ValueAnnotation } from "@/components/core/structuredValueTree";

/** OpenTelemetry status of a run or a component build. `unset` has not ended. */
export type RunStatus = "ok" | "error" | "unset";

/** A recorded run of a flow, without its payloads (`GET /monitor/runs`). */
export interface RunSummary {
  run_id: string;
  status: RunStatus;
  started_at: string | null;
  ended_at: string | null;
  latency_ms: number;
  session_id: string | null;
  /** Vertex IDs of the components that have a record in the run. */
  component_ids: string[];
  /** Set when a trigger event started the run. */
  trigger_event_id: string | null;
}

export interface RunListResponse {
  runs: RunSummary[];
  /** Pass both as `before` and `before_run_id` for the next page. */
  next_before: string | null;
  next_before_run_id: string | null;
}

/** A recorded value with its redaction and truncation notes beside it. */
export interface InspectedValue {
  value: unknown;
  annotations: ValueAnnotation[];
}

/** One build of a component in a run. Loops build a component more than once. */
export interface ComponentExecution {
  execution: number;
  status: RunStatus;
  started_at: string | null;
  ended_at: string | null;
  latency_ms: number;
  /** `value` is the error text, or null when the build did not fail. */
  error: InspectedValue;
  inputs: InspectedValue;
  outputs: InspectedValue;
  /** False when the run ended before the build reported a result. */
  outputs_recorded: boolean;
  logs: InspectedValue;
}

/**
 * - `recorded`: the component has at least one execution in the run.
 * - `not_executed`: the run exists, but the component has no record in it.
 * - `run_not_found`: no record of the run yet. Runs are recorded when they end.
 */
export type ComponentRunRecordState =
  | "recorded"
  | "not_executed"
  | "run_not_found";

/** One component's record in one run (`GET /monitor/runs/{run}/components/{id}`). */
export interface ComponentRunRecord {
  run_id: string;
  flow_id: string;
  component_id: string;
  run: {
    status: RunStatus;
    started_at: string | null;
    ended_at: string | null;
  } | null;
  state: ComponentRunRecordState;
  resolved_by: "attribute" | "derived_span_id" | null;
  /** How many builds the component has in the run. */
  execution_count: number;
  /** The requested build only, when `execution` was passed. */
  executions: ComponentExecution[];
}

export interface FlowRunsQueryParams {
  flowId: string | null | undefined;
  /** Runs per page; the server allows at most 100. */
  limit?: number;
  enabled?: boolean;
}

export interface ComponentRunRecordQueryParams {
  flowId: string | null | undefined;
  runId: string | null | undefined;
  componentId: string | null | undefined;
  /** Build number, counting from 1. */
  execution: number;
}
