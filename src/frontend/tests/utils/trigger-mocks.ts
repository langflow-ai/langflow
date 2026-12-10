import type { Page, Route } from "@playwright/test";

// ---------------------------------------------------------------------------
// Stateful fake of the triggers API for E2E tests.
//
// The fake keeps one in-memory ledger per page, so a mutation is visible to the
// next poll exactly as it would be on a real server. Capabilities follow
// `services/triggers/capabilities.py`: the UI under test renders the server's
// `allowed_actions` / `blocked_actions`, so the fake has to compute them the
// same way or the specs would pass against behaviour the server never has.
// ---------------------------------------------------------------------------

export type MockTriggerState =
  | "pending"
  | "active"
  | "paused"
  | "expired"
  | "needs_reconnect"
  | "error"
  | "dead";

export type MockTrigger = {
  id: string;
  flow_id: string;
  flow_name: string;
  user_id: string;
  owner_username: string;
  name: string;
  kind: string;
  provider: string | null;
  node_id: string | null;
  connection_id: string | null;
  config: Record<string, unknown>;
  state: MockTriggerState;
  max_attempts: number;
  next_fire_at: string | null;
  last_fired_at: string | null;
  last_error: string | null;
  admin_paused_at: string | null;
  /** The real event a capture last caught, kept as the trigger's sample. */
  sample_event_id: string | null;
  created_at: string;
  updated_at: string;
};

export type MockCaptureState =
  | "listening"
  | "captured"
  | "canceled"
  | "timed_out"
  | "failed";

/** One listening window, as `TriggerCaptureRead` reports it. */
export type MockCapture = {
  id: string;
  trigger_id: string;
  mode: "observe" | "sample_only";
  state: MockCaptureState;
  started_at: string | null;
  expires_at: string;
  ended_at: string | null;
  event_id: string | null;
  end_reason: string | null;
  started_by_user_id: string | null;
};

export type MockTriggerEvent = {
  id: string;
  trigger_id: string;
  dedupe_key: string;
  state:
    | "pending"
    | "claimed"
    | "dispatched"
    | "completed"
    | "skipped"
    | "failed"
    | "dead";
  attempt: number;
  available_at: string | null;
  payload: Record<string, unknown>;
  session_id: string | null;
  job_id: string | null;
  replay_of_event_id: string | null;
  error: string | null;
  created_at: string;
  updated_at: string;
};

export type MockConnection = {
  id: string;
  owner_id: string;
  ownership_mode: "user" | "instance";
  provider_key: string;
  name: string;
  display_name: string;
  status: "ready";
  health: "healthy";
  granted_scopes: string[];
  executing_identity: { identity: "user_delegated" };
  allow_non_interactive: boolean;
  has_credentials: boolean;
  health_checked_at: string | null;
  created_at: string;
  updated_at: string;
};

/** Mirrors `CONNECTION_NOT_AUTHORIZED_ERROR` in services/triggers/constants.py. */
export const CONNECTION_NOT_AUTHORIZED_ERROR = "connection_not_authorized";

/** Fast enough for a spec to watch a poll land, above the client's floor. */
export const TEST_TRIGGER_POLLING_INTERVAL = 1000;

const CONNECTION_PROVIDERS = new Set(["slack", "google", "microsoft"]);
const RETIRING_STATES = new Set<MockTriggerState>([
  "paused",
  "expired",
  "dead",
]);
/** `ARMED_TRIGGER_STATES`: the rows an operator bulk pause acts on. */
const ARMED_STATES = new Set<MockTriggerState>([
  "active",
  "error",
  "needs_reconnect",
]);
const ACTION_ORDER = [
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
type Action = (typeof ACTION_ORDER)[number];
/** `CAPTURE_UNSUPPORTED_KINDS`: kinds that never receive a provider event. */
const CAPTURE_UNSUPPORTED_KINDS = new Set(["schedule", "listener_selftest"]);
/** `CAPTURE_DEFAULT_TIMEOUT_S`. */
const CAPTURE_DEFAULT_TIMEOUT_S = 600;
/** `_SAMPLE_ONLY_STATES` and `_SAMPLE_ONLY_REASONS`: what a sample-only window can arm. */
const SAMPLE_ONLY_STATES = new Set<MockTriggerState>(["pending", "paused"]);
const SAMPLE_ONLY_REASONS = new Set([
  "pending",
  "ready_to_resume",
  "paused",
  "source_settings_changed",
]);
/** `SAMPLE_ONLY_EVENT_ERROR`: an event kept as a sample, never run. */
const SAMPLE_ONLY_EVENT_ERROR = "sample_only";

const NOW = "2026-10-16T09:00:00Z";
const MOCK_SIGNING_SECRET = "whsec_e2e_mock_signing_secret"; // pragma: allowlist secret

/**
 * `trigger_reason`. `sampleArmed` is whether a sample-only window holds the
 * row on, which outranks every other reason for an active row.
 */
function reasonOf(row: MockTrigger, sampleArmed = false): string | null {
  switch (row.state) {
    case "active":
      if (sampleArmed) return "listening_for_sample";
      return row.last_error ? "degraded" : null;
    case "pending":
      return row.last_error ? "config_invalid" : "pending";
    case "paused":
      return row.admin_paused_at ? "paused_by_admin" : "paused";
    case "needs_reconnect":
      return row.last_error === CONNECTION_NOT_AUTHORIZED_ERROR
        ? "consent_required"
        : "needs_reconnect";
    case "expired":
      return "expired";
    case "dead":
      return "dead";
    default:
      return "error";
  }
}

/** `can_listen_for_sample`: a trigger its owner left off can listen without running. */
function canListenForSample(row: MockTrigger, reason: string | null) {
  return (
    SAMPLE_ONLY_STATES.has(row.state) && SAMPLE_ONLY_REASONS.has(reason ?? "")
  );
}

/**
 * Port of `trigger_capabilities` for an owner with write and execute access.
 * The listener and canvas checks are left out: the specs run neither.
 */
function capabilitiesOf(
  row: MockTrigger,
  captureOpen = false,
  sampleArmed = false,
) {
  const reason = reasonOf(row, sampleArmed);
  const runBlock = RETIRING_STATES.has(row.state) ? reason : null;
  // On only for a sample: turning it on is a resume, and it is stopped by
  // stopping the window rather than by a pause.
  const sampling = reason === "listening_for_sample";
  const decisions = new Map<Action, string | null>();
  if (row.state !== "paused" && row.state !== "dead" && !sampling) {
    decisions.set("pause", null);
  }
  if (row.state !== "active" || sampling) {
    decisions.set("resume", row.state === "dead" ? "dead" : null);
  }
  decisions.set("test", runBlock);
  if (!CAPTURE_UNSUPPORTED_KINDS.has(row.kind)) {
    // `_listen_block`: a trigger that is on is observed; one its owner left
    // pending or paused is armed for a sample-only window. Stop stays
    // available whatever the state.
    if (captureOpen) decisions.set("stop_listening", null);
    else
      decisions.set(
        "listen",
        row.state === "active" || canListenForSample(row, reason)
          ? null
          : (reason ?? "error"),
      );
  }
  if (row.connection_id || CONNECTION_PROVIDERS.has(row.provider ?? "")) {
    decisions.set(
      "reconnect",
      row.state === "needs_reconnect" ? null : "reconnect_not_needed",
    );
  }
  decisions.set("replay", runBlock);
  decisions.set("delete", null);
  if (row.kind === "inbound_webhook") decisions.set("rotate_secret", null);

  const allowed: Action[] = [];
  const blocked: Partial<Record<Action, string>> = {};
  for (const action of ACTION_ORDER) {
    if (!decisions.has(action)) continue;
    const refusal = decisions.get(action);
    if (refusal == null) allowed.push(action);
    else blocked[action] = refusal;
  }
  return { reason, allowed_actions: allowed, blocked_actions: blocked };
}

export function buildMockTrigger(
  overrides: Partial<MockTrigger> & Pick<MockTrigger, "id">,
): MockTrigger {
  return {
    flow_id: "flow-e2e",
    flow_name: "E2E flow",
    user_id: "user-e2e",
    owner_username: "langflow",
    name: "Schedule",
    kind: "schedule",
    provider: null,
    node_id: null,
    connection_id: null,
    config: { cron_expression: "0 9 * * *", timezone: "UTC" },
    state: "pending",
    max_attempts: 5,
    next_fire_at: null,
    last_fired_at: null,
    last_error: null,
    admin_paused_at: null,
    sample_event_id: null,
    created_at: NOW,
    updated_at: NOW,
    ...overrides,
  };
}

export function buildMockConnection(
  overrides: Partial<MockConnection> & Pick<MockConnection, "id">,
): MockConnection {
  return {
    owner_id: "user-e2e",
    ownership_mode: "user",
    provider_key: "slack",
    name: "team_slack",
    display_name: "Team Slack",
    status: "ready",
    health: "healthy",
    granted_scopes: [],
    executing_identity: { identity: "user_delegated" },
    allow_non_interactive: false,
    has_credentials: true,
    health_checked_at: null,
    created_at: NOW,
    updated_at: NOW,
    ...overrides,
  };
}

export type TriggerMockOptions = {
  triggers?: MockTrigger[];
  events?: MockTriggerEvent[];
  connections?: MockConnection[];
  /**
   * Polls a push source answers `pending` for after enable before it settles
   * on `active`, the way a provider subscription takes a moment to land.
   */
  subscribePolls?: number;
};

export type TriggerMockServer = {
  triggers: Map<string, MockTrigger>;
  events: MockTriggerEvent[];
  connections: Map<string, MockConnection>;
  /** `METHOD /path` of every write the UI sent, in order. */
  writes: string[];
  /** Body of every bulk request, dry runs included. */
  bulkBodies: Record<string, unknown>[];
  /** Every listening window, newest first. */
  captures: MockCapture[];
  upsert: (trigger: MockTrigger) => void;
  /**
   * A real event from the provider, the way a listener or the ingress route
   * records one. An open capture on the trigger catches it as the sample.
   */
  deliver: (
    triggerId: string,
    payload: Record<string, unknown>,
  ) => MockTriggerEvent;
  /**
   * Moves the open capture's window into the past, as if it ran out. The
   * window keeps its length, as on the server, so the UI still reports how
   * long it listened.
   */
  expireCapture: (triggerId: string) => void;
};

export async function installTriggerMocks(
  page: Page,
  options: TriggerMockOptions = {},
): Promise<TriggerMockServer> {
  const server: TriggerMockServer = {
    triggers: new Map((options.triggers ?? []).map((row) => [row.id, row])),
    events: [...(options.events ?? [])],
    connections: new Map(
      (options.connections ?? []).map((row) => [row.id, row]),
    ),
    writes: [],
    bulkBodies: [],
    captures: [],
    upsert: (trigger) => server.triggers.set(trigger.id, trigger),
    deliver: (triggerId, payload) => {
      const row = server.triggers.get(triggerId);
      if (!row) throw new Error(`No mock trigger ${triggerId}`);
      // On only for a sample: the dispatcher keeps the event and never runs it.
      const event = addEvent(
        row,
        holds.has(row.id)
          ? {
              payload,
              state: "skipped",
              error: SAMPLE_ONLY_EVENT_ERROR,
              session_id: null,
              job_id: null,
            }
          : { payload },
      );
      const open = openCaptureOf(row.id);
      if (open) {
        Object.assign(open, {
          state: "captured",
          event_id: event.id,
          ended_at: new Date().toISOString(),
          end_reason: null,
        });
        row.sample_event_id = event.id;
        disarm(row);
      }
      return event;
    },
    expireCapture: (triggerId) => {
      const open = openCaptureOf(triggerId);
      if (!open) return;
      const length =
        Date.parse(open.expires_at) -
        Date.parse(open.started_at ?? open.expires_at);
      const expires = Date.now() - 1000;
      open.expires_at = new Date(expires).toISOString();
      open.started_at = new Date(expires - length).toISOString();
    },
  };
  const secrets = new Set<string>();
  const subscribing = new Map<string, number>();
  /**
   * Triggers a sample-only window holds on, mapped to the state it returns
   * them to (`restore_state` on a window not yet disarmed).
   */
  const holds = new Map<string, MockTriggerState>();
  let sequence = 0;
  const nextId = (prefix: string) => `${prefix}-${++sequence}`;
  const stamp = () =>
    new Date(Date.UTC(2026, 9, 16, 9, 0, sequence)).toISOString();

  // Capture windows run on the browser's clock, so its countdown is real.
  const newestCaptureOf = (triggerId: string) =>
    server.captures.find((capture) => capture.trigger_id === triggerId);
  /** `present_capture`: an open window past its expiry reads as timed out. */
  const presentCapture = (capture: MockCapture): MockCapture =>
    capture.state === "listening" &&
    Date.parse(capture.expires_at) <= Date.now()
      ? {
          ...capture,
          state: "timed_out",
          ended_at: capture.expires_at,
          end_reason: "timed_out",
        }
      : capture;
  const openCaptureOf = (triggerId: string) => {
    const newest = newestCaptureOf(triggerId);
    return newest && presentCapture(newest).state === "listening"
      ? newest
      : undefined;
  };
  /** `holds_for_sample`: the row is on only because a window armed it. */
  const sampleArmed = (row: MockTrigger) =>
    row.state === "active" && holds.has(row.id);
  /**
   * `disarm_capture`: once no window listens, put the trigger back. The
   * server does this at its next maintenance tick or on Stop listening; the
   * fake does it as the window ends, or on the next read after a timeout.
   */
  const disarm = (row: MockTrigger) => {
    const restore = holds.get(row.id);
    if (restore === undefined || openCaptureOf(row.id)) return;
    holds.delete(row.id);
    if (row.state === "active") {
      row.state = restore;
      row.last_error = null;
      row.updated_at = stamp();
    }
  };
  /** `_finish` with `failed`, for a window its trigger can no longer serve. */
  const failOpenCapture = (row: MockTrigger, endReason: string) => {
    const open = openCaptureOf(row.id);
    if (!open) return;
    Object.assign(open, {
      state: "failed",
      ended_at: new Date().toISOString(),
      end_reason: endReason,
    });
  };

  const read = (row: MockTrigger) => ({
    ...row,
    // The server's code for the one stored error these mocks write.
    last_error_code:
      row.last_error === CONNECTION_NOT_AUTHORIZED_ERROR
        ? "connection_not_authorized"
        : null,
    binding_target: "draft",
    deployment_id: null,
    flow_version_id: null,
    session_policy: "per_event",
    concurrency_limit: 1,
    capture: (() => {
      const newest = newestCaptureOf(row.id);
      return newest ? presentCapture(newest) : null;
    })(),
    ...capabilitiesOf(
      row,
      openCaptureOf(row.id) !== undefined,
      sampleArmed(row),
    ),
  });

  const settleSubscription = (row: MockTrigger) => {
    const left = subscribing.get(row.id);
    if (left === undefined) return;
    if (left <= 0) {
      subscribing.delete(row.id);
      row.state = "active";
      row.updated_at = stamp();
    } else {
      subscribing.set(row.id, left - 1);
    }
  };

  const addEvent = (
    row: MockTrigger,
    overrides: Partial<MockTriggerEvent>,
  ): MockTriggerEvent => {
    const id = nextId("evt");
    const created = stamp();
    const event: MockTriggerEvent = {
      id,
      trigger_id: row.id,
      dedupe_key: `${row.kind}:${id}`,
      state: "completed",
      attempt: 0,
      available_at: created,
      payload: {},
      session_id: `session-${id}`,
      job_id: `job-${id}`,
      replay_of_event_id: null,
      error: null,
      created_at: created,
      updated_at: created,
      ...overrides,
    };
    server.events.unshift(event);
    row.last_fired_at = created;
    return event;
  };

  // The real config route answers with everything else the app needs; only
  // the poll interval is tightened so specs watch convergence in seconds.
  await page.route(/\/api\/v1\/config\/?(\?.*)?$/, async (route) => {
    const response = await route.fetch();
    const json = await response.json();
    await route.fulfill({
      response,
      json: {
        ...json,
        trigger_polling_interval: TEST_TRIGGER_POLLING_INTERVAL,
      },
    });
  });

  await page.route(
    /\/api\/v1\/connections(\/[^/?]+)?\/?(\?.*)?$/,
    async (route) => {
      const request = route.request();
      const id = new URL(request.url()).pathname.match(
        /\/connections\/([^/]+)\/?$/,
      )?.[1];
      if (request.method() === "GET" && !id) {
        await route.fulfill({ json: [...server.connections.values()] });
        return;
      }
      const connection = id ? server.connections.get(id) : undefined;
      if (request.method() === "PATCH" && connection) {
        server.writes.push(`PATCH /connections/${id}`);
        Object.assign(connection, request.postDataJSON(), {
          updated_at: stamp(),
        });
        await route.fulfill({ json: connection });
        return;
      }
      await route.fulfill({ status: 404, json: { detail: "Not found" } });
    },
  );

  await page.route(
    /\/api\/v1\/triggers(\/.*)?(\?.*)?$/,
    async (route: Route) => {
      const request = route.request();
      const method = request.method();
      const url = new URL(request.url());
      const path = url.pathname.replace(/^.*\/api\/v1\/triggers/, "");
      const segments = path.split("/").filter(Boolean);

      if (method !== "GET") server.writes.push(`${method} /triggers${path}`);

      // Collection
      if (segments.length === 0 && method === "GET") {
        const flowId = url.searchParams.get("flow_id");
        const provider = url.searchParams.get("provider");
        const state = url.searchParams.get("state");
        const rows = [...server.triggers.values()].filter(
          (row) =>
            (!flowId || row.flow_id === flowId) &&
            (!provider || row.provider === provider) &&
            (!state || row.state === state),
        );
        rows.forEach(settleSubscription);
        rows.forEach(disarm);
        const operator = url.searchParams.get("scope") === "all";
        const limit = Number(url.searchParams.get("limit") ?? 50);
        const offset = Number(url.searchParams.get("offset") ?? 0);
        await route.fulfill({
          json: rows.slice(offset, offset + limit).map((row) => {
            const body = read(row);
            if (!operator) delete (body as Partial<typeof body>).owner_username;
            return body;
          }),
        });
        return;
      }

      if (segments[0] === "bulk" && method === "POST") {
        const action = segments[1] as "pause" | "resume";
        const body = request.postDataJSON() as {
          provider?: string;
          trigger_ids?: string[];
          dry_run?: boolean;
        };
        server.bulkBodies.push(body);
        const matched = [...server.triggers.values()].filter(
          (row) =>
            (!body.provider || row.provider === body.provider) &&
            (!body.trigger_ids || body.trigger_ids.includes(row.id)),
        );
        // `_pausable` / `_resumable` in services/triggers/operator.py: resume
        // only undoes an admin pause, never an owner's.
        const changed = matched.filter((row) =>
          action === "pause"
            ? ARMED_STATES.has(row.state)
            : row.state === "paused" && row.admin_paused_at !== null,
        );
        if (!body.dry_run) {
          for (const row of changed) {
            if (action === "pause" && holds.has(row.id)) {
              // `release_sample_hold`: on only for a sample, so the window
              // ends and the owner's own state comes back, unmarked.
              failOpenCapture(row, "paused_by_admin");
              disarm(row);
              continue;
            }
            row.state = action === "pause" ? "paused" : "active";
            row.admin_paused_at = action === "pause" ? stamp() : null;
            row.updated_at = stamp();
          }
        }
        await route.fulfill({
          json: {
            action,
            dry_run: Boolean(body.dry_run),
            matched: matched.length,
            changed: changed.map((row) => row.id),
            unchanged: matched
              .filter((row) => !changed.includes(row))
              .map((row) => row.id),
            failed: [],
            owners: new Set(matched.map((row) => row.user_id)).size,
          },
        });
        return;
      }

      const row = server.triggers.get(decodeURIComponent(segments[0]));
      if (!row) {
        await route.fulfill({
          status: 404,
          json: { detail: "Trigger not found" },
        });
        return;
      }
      const sub = segments[1];

      if (!sub && method === "GET") {
        settleSubscription(row);
        disarm(row);
        const body = read(row);
        // The single-trigger route has no list-only fields.
        delete (body as Partial<typeof body>).flow_name;
        delete (body as Partial<typeof body>).owner_username;
        await route.fulfill({ json: body });
        return;
      }
      if (!sub && method === "DELETE") {
        server.triggers.delete(row.id);
        await route.fulfill({ status: 204, body: "" });
        return;
      }
      if (sub === "enable" && method === "POST") {
        // `promote_to_observe`: turning it on makes it the owner's, and an
        // open sample-only window keeps listening as an observe window.
        holds.delete(row.id);
        const sampleWindow = openCaptureOf(row.id);
        if (sampleWindow?.mode === "sample_only") sampleWindow.mode = "observe";
        const connection = row.connection_id
          ? server.connections.get(row.connection_id)
          : undefined;
        if (connection && !connection.allow_non_interactive) {
          row.state = "needs_reconnect";
          row.last_error = CONNECTION_NOT_AUTHORIZED_ERROR;
        } else if (row.provider && (options.subscribePolls ?? 0) > 0) {
          row.state = "pending";
          row.last_error = null;
          subscribing.set(row.id, options.subscribePolls ?? 0);
        } else {
          row.state = "active";
          row.last_error = null;
          row.next_fire_at =
            row.kind === "schedule" ? "2026-10-17T09:00:00Z" : null;
        }
        row.admin_paused_at = null;
        row.updated_at = stamp();
        await route.fulfill({ json: read(row) });
        return;
      }
      if (sub === "disable" && method === "POST") {
        // The owner's pause outranks a window: it ends, and the disarm that
        // follows leaves the trigger paused.
        failOpenCapture(row, "paused");
        holds.delete(row.id);
        row.state = "paused";
        subscribing.delete(row.id);
        row.updated_at = stamp();
        await route.fulfill({ json: read(row) });
        return;
      }
      if (sub === "test" && method === "POST") {
        const event = addEvent(row, {
          dedupe_key: `test:${row.id}:${sequence + 1}`,
          payload: { test: true, source: row.kind },
        });
        await route.fulfill({ json: event });
        return;
      }
      if (sub === "events" && segments[2] && method === "GET") {
        const event = server.events.find(
          (candidate) =>
            candidate.trigger_id === row.id &&
            candidate.id === decodeURIComponent(segments[2]),
        );
        await route.fulfill(
          event
            ? { json: event }
            : { status: 404, json: { detail: "Event not found" } },
        );
        return;
      }
      if (sub === "capture" && method === "POST") {
        const { reason, blocked_actions } = capabilitiesOf(
          row,
          openCaptureOf(row.id) !== undefined,
          sampleArmed(row),
        );
        const open = openCaptureOf(row.id);
        if (open) {
          await route.fulfill({ status: 200, json: presentCapture(open) });
          return;
        }
        const refusal = CAPTURE_UNSUPPORTED_KINDS.has(row.kind)
          ? "listen_unsupported"
          : (blocked_actions.listen ?? null);
        if (refusal) {
          await route.fulfill({
            status: 409,
            json: {
              detail: {
                code: refusal,
                message: `Cannot listen: ${reason ?? refusal}.`,
              },
            },
          });
          return;
        }
        const body = (request.postDataJSON() ?? {}) as { timeout_s?: number };
        // A trigger that is on is observed. One its owner left off is armed
        // for the window, and one an earlier window still holds stays held.
        const sampleOnly = row.state !== "active" || holds.has(row.id);
        if (row.state !== "active") {
          holds.set(row.id, row.state);
          row.state = "active";
          row.updated_at = stamp();
        }
        const started = Date.now();
        const capture: MockCapture = {
          id: nextId("cap"),
          trigger_id: row.id,
          mode: sampleOnly ? "sample_only" : "observe",
          state: "listening",
          started_at: new Date(started).toISOString(),
          expires_at: new Date(
            started + (body.timeout_s ?? CAPTURE_DEFAULT_TIMEOUT_S) * 1000,
          ).toISOString(),
          ended_at: null,
          event_id: null,
          end_reason: null,
          started_by_user_id: row.user_id,
        };
        server.captures.unshift(capture);
        await route.fulfill({ status: 201, json: capture });
        return;
      }
      if (sub === "capture" && method === "DELETE") {
        const open = openCaptureOf(row.id);
        if (open) {
          Object.assign(open, {
            state: "canceled",
            ended_at: new Date().toISOString(),
            end_reason: "canceled",
          });
        }
        // Stop listening disarms right away, not at the next tick.
        disarm(row);
        await route.fulfill({ status: 204, body: "" });
        return;
      }
      if (sub === "events" && method === "GET") {
        const limit = Number(url.searchParams.get("limit") ?? 50);
        const offset = Number(url.searchParams.get("offset") ?? 0);
        const eventFilter = url.searchParams.get("filter");
        if (limit > 200) {
          await route.fulfill({
            status: 422,
            json: { detail: "Maximum page size is 200" },
          });
          return;
        }
        await route.fulfill({
          json: server.events
            .filter((event) => event.trigger_id === row.id)
            .filter((event) => {
              const isReplay =
                event.replay_of_event_id !== null ||
                event.dedupe_key.startsWith("replay:");
              switch (eventFilter) {
                case "failed":
                  return event.state === "failed" || event.state === "dead";
                case "replays":
                  return isReplay;
                case "tests":
                  return event.dedupe_key.startsWith("test:") && !isReplay;
                default:
                  return true;
              }
            })
            .slice(offset, offset + limit),
        });
        return;
      }
      if (sub === "replay" && method === "POST") {
        const { event_id } = request.postDataJSON() as { event_id: string };
        const original = server.events.find((event) => event.id === event_id);
        if (!original) {
          await route.fulfill({
            status: 404,
            json: { detail: "Event not found" },
          });
          return;
        }
        const event = addEvent(row, {
          payload: original.payload,
          replay_of_event_id: original.id,
          dedupe_key: `replay:${original.id}:${sequence + 1}`,
        });
        await route.fulfill({ json: event });
        return;
      }
      if (sub === "ingress" && method === "GET") {
        await route.fulfill({ json: ingressOf(row, secrets.has(row.id)) });
        return;
      }
      if (sub === "signing-secret" && method === "POST") {
        secrets.add(row.id);
        await route.fulfill({
          json: {
            ...ingressOf(row, true),
            signing_secret: MOCK_SIGNING_SECRET,
          },
        });
        return;
      }
      await route.fulfill({
        status: 405,
        json: { detail: "Method not allowed" },
      });
    },
  );

  return server;
}

function ingressOf(row: MockTrigger, hasSecret: boolean) {
  const publicId = `pub-${row.id}`;
  return {
    trigger_id: row.id,
    public_id: hasSecret ? publicId : null,
    ingress_url: hasSecret
      ? `http://localhost:7860/api/v1/triggers/ingress/${publicId}`
      : null,
    has_signing_secret: hasSecret,
  };
}

export { MOCK_SIGNING_SECRET };
