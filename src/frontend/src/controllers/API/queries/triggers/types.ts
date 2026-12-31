/**
 * Wire types for triggers and their event ledger.
 *
 * These mirror the backend schemas
 * (`services/database/models/trigger/schemas.py`), so field names stay
 * snake_case. The UI renders `allowed_actions`, `blocked_actions` and `reason`
 * as the server computes them and never re-derives them from `state`.
 */

export type Iso8601 = string;

export const TRIGGER_STATES = [
  "pending",
  "active",
  "paused",
  "expired",
  "needs_reconnect",
  "error",
  "dead",
] as const;
export type TriggerState = (typeof TRIGGER_STATES)[number];

/** Per-trigger operations, in the display order the server uses. */
export const TRIGGER_ACTIONS = [
  "pause",
  "resume",
  "test",
  "listen",
  "stop_listening",
  "reconnect",
  "replay",
  "delete",
  "rotate_secret",
] as const;
export type TriggerAction = (typeof TRIGGER_ACTIONS)[number];

/** State reasons: `TriggerRead.reason`, and values in `blocked_actions`. */
export const TRIGGER_STATE_REASONS = [
  "pending",
  "config_invalid",
  "run_at_passed",
  "degraded",
  "listener_unavailable",
  "paused",
  "paused_by_admin",
  "node_removed",
  "source_settings_changed",
  "error",
  "needs_reconnect",
  "ready_to_resume",
  "consent_required",
  "expired",
  "dead",
  // On only because a builder listens for a sample on a trigger that was off.
  "listening_for_sample",
] as const;

/** Caller reasons: only ever values in `blocked_actions`. */
export const TRIGGER_CALLER_REASONS = [
  "multiple_triggers",
  "insufficient_permission",
  "not_connection_owner",
  "reconnect_not_needed",
] as const;

export type TriggerStateReason = (typeof TRIGGER_STATE_REASONS)[number];
export type TriggerCallerReason = (typeof TRIGGER_CALLER_REASONS)[number];
export type TriggerReason = TriggerStateReason | TriggerCallerReason;

/**
 * How a capture treats the events that arrive while it listens. `observe`
 * leaves delivery alone: the captured event also runs the flow. `sample_only`
 * turns on a trigger that was off for the window only: every event is kept as
 * a sample and none runs the flow.
 */
export type TriggerCaptureMode = "observe" | "sample_only";

/** Only `listening` is open; every other state is how the window ended. */
export type TriggerCaptureState =
  | "listening"
  | "captured"
  | "canceled"
  | "timed_out"
  | "failed";

/**
 * One window spent listening for a real event. An open window past
 * `expires_at` already reads as `timed_out` from the server.
 */
export interface TriggerCaptureRead {
  id: string;
  trigger_id: string;
  mode: TriggerCaptureMode;
  state: TriggerCaptureState;
  started_at: Iso8601 | null;
  expires_at: Iso8601;
  ended_at: Iso8601 | null;
  /** The captured event, set only when `state` is `captured`. */
  event_id: string | null;
  /** `canceled`, `timed_out`, or the trigger's state reason when it `failed`. */
  end_reason: string | null;
  started_by_user_id: string | null;
}

export interface TriggerRead {
  id: string;
  flow_id: string;
  user_id: string | null;
  name: string;
  kind: string;
  provider: string | null;
  node_id: string | null;
  connection_id: string | null;
  config: Record<string, unknown>;
  state: TriggerState;
  binding_target: string;
  deployment_id: string | null;
  flow_version_id: string | null;
  session_policy: string;
  concurrency_limit: number;
  max_attempts: number;
  next_fire_at: Iso8601 | null;
  last_fired_at: Iso8601 | null;
  last_error: string | null;
  /** Stable code for `last_error`; the UI shows a known one in the reader's language. */
  last_error_code?: string | null;
  admin_paused_at?: Iso8601 | null;
  created_at: Iso8601 | null;
  updated_at: Iso8601 | null;
  reason?: TriggerStateReason | null;
  allowed_actions?: TriggerAction[];
  blocked_actions?: Partial<Record<TriggerAction, TriggerReason>>;
  /** Filled on list responses. */
  flow_name?: string | null;
  /** Operator view (`scope=all`) only. */
  owner_username?: string | null;
  /** The newest capture on this trigger, open or ended. */
  capture?: TriggerCaptureRead | null;
  /** The event of the newest successful capture, while its ledger row exists. */
  sample_event_id?: string | null;
}

export type TriggerListScope = "mine" | "all";

export interface TriggerListParams {
  flowId?: string;
  scope?: TriggerListScope;
  provider?: string;
  state?: TriggerState;
  limit?: number;
  offset?: number;
}

export const TRIGGER_EVENT_STATES = [
  "pending",
  "claimed",
  "dispatched",
  "completed",
  "skipped",
  "failed",
  "dead",
] as const;
export type TriggerEventState = (typeof TRIGGER_EVENT_STATES)[number];

/** What started a trigger-run Playground session. */
export interface TriggerSessionRead {
  session_id: string;
  trigger_id: string;
  trigger_name: string;
  kind: string;
  provider: string | null;
  /** When the session's first event arrived; a shared session spans many runs. */
  started_at: string;
}

/** The events drawer's filters the server applies; "all" sends none. */
export type TriggerEventFilterParam =
  | "failed"
  | "skipped"
  | "replays"
  | "tests";

export interface TriggerEventRead {
  id: string;
  trigger_id: string;
  dedupe_key: string;
  state: TriggerEventState;
  attempt: number;
  available_at: Iso8601 | null;
  /** Normalized payload only; the raw provider request never reaches the browser. */
  payload: Record<string, unknown>;
  session_id: string | null;
  job_id: string | null;
  replay_of_event_id: string | null;
  error: string | null;
  /** Bounded public explanation supplied by the server, never a raw traceback. */
  error_detail?: string | null;
  created_at: Iso8601 | null;
  updated_at: Iso8601 | null;
}

export interface TriggerIngressRead {
  trigger_id: string;
  public_id: string | null;
  ingress_url: string | null;
  has_signing_secret: boolean;
}

/** The one response that carries the plaintext secret; never cache it. */
export interface TriggerSigningSecretRead extends TriggerIngressRead {
  signing_secret: string;
}

export type TriggerBulkAction = "pause" | "resume";

export interface TriggerBulkRequest {
  provider?: string;
  kind?: string;
  trigger_ids?: string[];
  dry_run?: boolean;
}

export interface TriggerBulkFailure {
  trigger_id: string;
  detail: string;
}

export interface TriggerBulkResult {
  action: TriggerBulkAction;
  dry_run: boolean;
  matched: number;
  changed: string[];
  unchanged: string[];
  failed: TriggerBulkFailure[];
  owners: number;
}
