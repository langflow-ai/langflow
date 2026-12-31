# Trigger event capture

A builder can listen for one real event on a trigger while building its flow. The first real event the trigger runs inside a listening window becomes the trigger's sample, so the builder can inspect the fields a provider actually sends instead of the synthetic body of a test event.

This note covers the backend (the capture table, four routes, the dispatcher hook, and the capability answers) and the frontend (the node control, the badge, and the events drawer). It also covers sample-only mode, which lets a builder listen on a trigger that is not on without running the flow.

## Webhook modes

Add **Webhook** from **Input & Output**. By default, the sender uses the flow's webhook URL and a Langflow API key. Turn on **Signed requests** and save the flow to create a pending trigger. Create a signing secret and point the sender at the trigger URL. Use **Enabled** for automatic runs or **Listen for test event** to capture a sample.

The Webhook node keeps the same JSON output in both modes. For example, a Parser that reads `{order}` still works after the switch. The event inspector shows the full event, including the request body under `payload.delivery`.

Turning off **Signed requests** and saving pauses the trigger and restores the flow URL for this node. Turning signing back on reuses the trigger and its history. The owner must enable it again to resume automatic runs.

Existing **Inbound Webhook** nodes keep their Event output, including the event metadata. The editor keeps their template available to load saved flows and omits it from the sidebar when Webhook supports signing.

## Behavior

A capture is a listening window on one trigger. It opens in one of two modes, chosen by the trigger's state when the builder starts listening:

- **`observe`**, on a trigger that is on (`active`). Observe mode never changes delivery. The event that becomes the sample runs the flow exactly as it would have without the capture. Nothing is held back, consumed, or run twice.
- **`sample_only`**, on a trigger its owner left `pending` or `paused`. Listening turns the trigger on for the window only, and no event in the window runs the flow. See [Sample-only mode](#sample-only-mode).

The rest of this section describes `observe` mode.

An event fills a window only when all of these are true:

- The dispatcher submitted it. The claim runs after hint expansion, the provider's delivery filter, connection preflight, and quota, so an event the trigger drops never becomes a sample. For example, a GitLab bot event on a trigger that excludes bots is not captured.
- It came from the provider. Test rows (`test:` keys), replay rows (`replay:` keys or a `replay_of_event_id`), and source hint rows (`_source_hint` in the payload) never fill a window.
- Its ledger row was created at or after the window opened. A row queued earlier and dispatched later is not captured.
- The window has not expired, and the trigger is still `active`.

The claim runs in the same transaction that records the event as dispatched, including a job recovered after a crash. It has two steps:

1. One indexed read on `uq_trigger_capture_open` finds the trigger's open window. With no window open, the common case, this read is the only statement the capture adds to a dispatch.
2. Only when a window is open, the guarded update that fills it runs inside a savepoint. A failed claim is logged as a warning, and the savepoint keeps it from undoing the dispatch accounting.

The read runs outside the savepoint, like the dispatcher's other statements after a submit. If it fails on PostgreSQL, the transaction fails as it would for any of those statements, and the lease sweep attaches the submitted job later.

### One window, one sample

At most one window per trigger is open. The partial unique index `uq_trigger_capture_open` on `trigger_capture(trigger_id) WHERE state = 'listening'` enforces this. Starting again while a window is open returns that window.

Every transition out of `listening` is a conditional update guarded on `state = 'listening'`. The dispatcher's claim, a cancel, and the maintenance pass therefore cannot each end the same window, and two events cannot both become its sample.

### How a window ends

| End | Written by | `state` | `end_reason` |
|---|---|---|---|
| An event fills it | Dispatcher | `captured` | None |
| The builder stops listening | `DELETE /capture` | `canceled` | `canceled` |
| The timeout passes | Source maintenance pass, or a later start or cancel | `timed_out` | `timed_out` |
| The trigger leaves `active` | Source maintenance pass | `failed` | The trigger's state reason, such as `paused` or `needs_reconnect` |

A `sample_only` window also stays open while the trigger it armed is `pending` with no error, because a push source stays `pending` until its subscription completes.

The maintenance pass runs first in the dispatcher's source-maintenance tick. Reads report an open window past its expiry as `timed_out` before that pass records it. A client never counts below zero, even when no instance runs the dispatcher.

The default timeout is 600 seconds. A client may choose 60 to 1,800 seconds.

## Sample-only mode

A builder often wires a trigger before they want it to run. Sample-only mode lets them listen for a real event on that trigger without turning it on for good and without running the flow.

### Arming

`POST /capture` on a trigger that is not on arms it for the window. Only a state the owner chose qualifies:

| State | Reasons that can arm |
|---|---|
| `pending` | `pending`, `ready_to_resume` |
| `paused` | `paused`, `source_settings_changed` |

Every other state and reason is refused with its own code, as before. That covers an admin pause, a removed node, invalid settings, a revoked connection, an error, an expired subscription, and a dead trigger. Each needs its own fix first, and a sample window never overrides it.

Arming goes through `TriggerService.enable`, the same path as `POST /enable`. It runs the trigger policy check with the `enable` purpose, the canvas and node checks, the connection admission checks, and the provider's `prepare` step. A refusal there refuses the start the same way `/enable` refuses: 403 for a policy denial, with the denial recorded, and 409 for any other reason. Nothing is armed and no window opens.

The new window records the state to return to in `restore_state`, and `listen_start` audits it. Arming and the window commit together. A push source stays `pending` after the commit and subscribes the way `/enable` does. If the subscription fails, the window ends as `failed` with `end_reason` `error`, and the trigger goes back to `restore_state` with no error.

### What happens to events

While a `sample_only` window holds the trigger on, the dispatcher keeps each real event and never runs it:

1. The dispatcher reads the trigger's windows once, by the event's `created_at`. Test and replay rows skip the read and run as they always do.
2. The event passes the same hint expansion, delivery filter, policy check, and connection preflight a run would. An event the trigger would drop is dropped, not kept.
3. Instead of submitting a run, the dispatcher marks the event `skipped` with the error `sample_only`. No run quota is reserved.
4. The first such event fills the window, so it becomes the sample.

Every later event in the window is kept the same way. An event that arrives after the window ended, while the trigger is still held on, is kept too. So is a row the dispatcher claimed before a disarm and processed after it. The dispatcher matches such a row to its window by when the row was created.

### Disarming

A window holds its trigger on until it is disarmed. Disarming takes the trigger's write lock, as `/disable` does, and has two steps:

1. The trigger returns to `restore_state` through `revoke_for_trigger` when it is in one of these states. For a source provider, that enqueues the same provider cleanup a pause enqueues, so the remote webhook or subscription is removed.
   - The state the window armed it into: `active`, or `pending` with no error while a push source subscribes.
   - `error` or `needs_reconnect`. The system moves a trigger there only after it was armed, so the window's own arming led there. The trigger keeps its `last_error`, so a restored `pending` trigger reads `config_invalid` until a save clears the error, and a restored `paused` trigger carries the error beside its `paused` reason.
2. Every queued, non-test row created during the window is marked `skipped` with `sample_only`. A row left `pending` would otherwise wait forever on a trigger that is no longer on.

`DELETE /capture` disarms right away, including a window that already ended. Otherwise the source maintenance tick disarms each ended window after it ends stale windows, and the cleanup pass at the end of the same tick removes the remote subscription.

A pause by the owner or an administrator is never undone by a disarm. Neither is a `pending` trigger with an error, which a source listener records when it finds the configuration invalid.

Restoring `error` and `needs_reconnect` keeps a rule that other code relies on: a trigger in an armed state (`active`, `error`, `needs_reconnect`) is one its owner turned on. A canvas save moves a Slack trigger from `error` back to `active` when its configuration validates again, and an operator's bulk resume re-arms what their bulk pause took out. Left in `error` or `needs_reconnect`, a trigger armed only for a sample would be turned on by either one.

### Lock order

Every writer of a window takes the trigger's write lock first, then writes the window: a start, a cancel, the disarm, an operator's bulk pause, and `enable` when it hands a window to the owner. A cancel that races an enable on the same trigger therefore waits for it on PostgreSQL, rather than deadlocking with it.

### Operator bulk pause

An operator's bulk pause takes out armed triggers and marks each as paused by an administrator, so their bulk resume can re-arm it. A trigger that is armed only for a sample is not paused that way. Instead, its open window ends as `failed` with the reason `paused_by_admin`, and the trigger is disarmed back to `restore_state` with no administrator mark. The operator's audit row carries `outcome: sample_listening_ended`. A later bulk resume leaves the trigger alone, because its owner never turned it on.

### Turning the trigger on

`TriggerService.enable` hands a held trigger to its owner. An open `sample_only` window becomes an `observe` window, so the builder keeps listening and later events run. An ended window stops holding the trigger, and the rows it kept stay `skipped`.

### Listening again

Starting again while an ended window still holds the trigger on keeps the trigger on. The new window carries the earlier `restore_state`, and the earlier window is disarmed at the new window's `started_at`, so no event falls between the two.

## API

All routes live under `/api/v1/triggers` and use the existing trigger route guards. Each route checks its own flow action. A caller with no access to the flow gets 404. A caller who can read the flow but not write it gets 403 on start and cancel.

| Route | Permission | Behavior |
|---|---|---|
| `POST /{trigger_id}/capture` | Flow write | Opens a window and answers 201, or returns the open one with 200. On a trigger that is not on, arms it for a `sample_only` window. The body is optional: `{"timeout_s": 600}`. Audits `trigger:listen_start` when it opens a window, with `mode` and, for a sample-only window, `restore_state`. |
| `GET /{trigger_id}/capture` | Flow read | The newest capture, open or ended, with the captured event embedded as `event`. Answers 404 when the trigger has never listened. |
| `DELETE /{trigger_id}/capture` | Flow write | Stops listening, and disarms a trigger a sample-only window holds on. Answers 204 whether or not a window was open. Audits `trigger:listen_cancel` only when it ended a window. |
| `GET /{trigger_id}/events/{event_id}` | Flow read | One ledger row, scoped to its trigger. Lets a client open a sample that is past the first page of events. An event of another trigger is 404. |

Starting and canceling need flow write rather than execute, because neither runs the flow. Flow write is also what `/enable` needs, so arming a trigger for a sample grants nothing the builder could not already do.

A start that the trigger cannot serve answers 409 with `{"code", "message"}`, through the same `refusal_detail` the enable route uses. A policy denial while arming answers 403 with the code `policy_blocked` or `governance_blocked`, as `/enable` does, and writes a `trigger:policy_denied` audit row with the purpose `enable` even when the optional authorization audit is off. A blocked integration action answers 403 with its `error_code` and `provider`, also as `/enable` does. On a kind that can listen, the code matches `blocked_actions.listen` on the trigger's read. For a trigger that waits on a reconnect, the route reads the connection the same way the read does, so a repaired connection answers `ready_to_resume`, not `needs_reconnect`.

| Code | When |
|---|---|
| `listen_unsupported` | A `schedule` or `listener_selftest` trigger. Neither receives provider events. The message suggests a test event instead. |
| `paused_by_admin`, `node_removed`, `config_invalid`, `needs_reconnect`, `consent_required`, `error`, `expired`, `dead` | The trigger's own state reason. |
| Any `/enable` refusal code, such as `multiple_triggers` or `background_runs_not_allowed` | Arming for a sample-only window was refused. |
| `listener_unavailable` | The trigger is fed only by `langflow listeners`, and no listener process serves this database. The window could only time out. |

Every trigger read (`TriggerRead`) also carries two new fields, filled with one batched query per page:

- `capture`: the newest capture, open or ended, as `TriggerCaptureRead`.
- `sample_event_id`: the event of the newest `captured` capture whose ledger row still exists.

## Capabilities

`TriggerAction` gains `listen` and `stop_listening`. Both follow the existing allowed, blocked, or absent vocabulary:

- Absent for `schedule` and `listener_selftest` kinds, as `rotate_secret` is absent for every kind except the inbound webhook.
- `listen` is allowed on an `active` trigger for a caller with flow write.
- `listen` is allowed on a trigger that can arm for a sample, as listed in [Arming](#arming). Whatever blocks `resume` blocks it too, such as `multiple_triggers`.
- `listen` is blocked with the trigger's state reason on any other trigger that is not `active`. A state reason outranks a caller reason, as it does for the other actions.
- `listen` is blocked with `listener_unavailable` when no listener process serves a listener-fed trigger.
- `stop_listening` replaces `listen` while a window is open. It stays available after the trigger stops, because canceling only ends the window.

`TriggerReason` gains two codes:

- `listen_unsupported` is used only as a refusal code for a start on a kind that cannot listen, never as a capability reason.
- `listening_for_sample` is the state reason of an `active` trigger that a sample-only window holds on. It outranks every other reason for an `active` row, including `listener_unavailable`. While it applies, the trigger offers `resume`, which turns it on for real, and hides `pause`, because the owner never turned it on.

## Data model

Revision `7ef5ddc25726` adds the `trigger_capture` table:

| Column | Notes |
|---|---|
| `id` | Primary key |
| `trigger_id` | Cascades with the trigger |
| `started_by_user_id` | Set to null when that user is removed or erased |
| `mode` | `observe` or `sample_only` |
| `state` | `listening`, `captured`, `canceled`, `timed_out`, or `failed` |
| `started_at` | Database clock, the same clock that stamps a ledger row's `created_at` |
| `expires_at`, `ended_at` | Window bounds |
| `restore_state` | The trigger state a `sample_only` window returns its trigger to. Null on an `observe` window, and cleared when the owner turns the trigger on. |
| `disarmed_at` | When a `sample_only` window stopped holding its trigger on. A window with `restore_state` set and `disarmed_at` null holds its trigger. |
| `event_id` | The sample. Set to null when the ledger row is purged. |
| `end_reason` | See the table in "How a window ends" |

A separate table keeps the sample pointer off `trigger`. A canvas save rewrites trigger rows, and a pointer from `trigger` to `trigger_event` would make the two tables reference each other.

On SQLite, `started_at` and a ledger row's `created_at` are both stored to the second. An event created in the same second as the window opened counts as inside the window.

On PostgreSQL, `started_at` is the start of the listen request's transaction, not the moment the window commits. An event created while the request waits for the trigger lock counts as inside the window, because it arrived after the builder asked to listen. The rule only keeps out events that were already waiting before that request.

## Retention and deletion

- Deleting a trigger deletes its ledger rows and then its captures, in `cleanup.delete_triggers`, because SQLite does not enforce the foreign key cascades. Ledger rows go first because that is the order the dispatcher locks them in when it fills a window, so a deletion cannot deadlock with a dispatch on PostgreSQL.
- Ledger purge deletes ended captures with the same cutoff as ledger rows, counted from when the capture ended. An open capture is kept. The two conditions are independent. A ledger row goes once it is terminal and its `created_at` passes the cutoff, so a sample that is still `dispatched` can outlive its capture, and a capture that ended recently can outlive its sample. The purge clears `event_id` on a capture whose sample it deletes, because SQLite does not enforce `ON DELETE SET NULL`.
- `sample_event_id` joins the ledger, so a purged sample is never reported. `GET /capture` returns the capture without `event` in that case.
- The data-subject inventory lists `trigger_capture`. A builder erase clears `started_by_user_id` on captures the builder started on someone else's trigger. Captures on the builder's own triggers go with those triggers.

## Frontend

The frontend renders the server's answers as given. It never decides from `state` whether a trigger can listen; it reads `listen` and `stop_listening` from `allowed_actions` and `blocked_actions`.

### Listen versus Send test event

Open the status badge to choose between the two actions. The popover takes focus when it opens. Hover over an action or tab to it to see its tooltip.

| Action | What it does | Tooltip |
|---|---|---|
| **Send test event** | Runs the flow with a synthetic example body. | "Runs the flow with a synthetic example event." |
| **Listen for test event** | Waits for one real event from the provider. | "Waits for one real event from {provider}." On a trigger that is off: "Waits for one real event from {provider} and keeps it as a sample without running the flow." |

In the events drawer, a test row is tagged **Test (synthetic)**, and the captured sample is tagged **Sample**.

### Node control

`TriggerListenControl` renders in the trigger node's body, under the Enabled controls. It renders nothing when the server offers neither action, so a Schedule trigger has no Listen control.

The idle node explains that an enabled trigger runs automatically. When the owner turns the trigger off, the node explains how to capture a sample without running the flow. Use **Listen for test event** in the badge popover to inspect the next real event. If an admin paused the trigger, the node explains why it needs to resume before it can receive a sample. A blocked Listen button stays focusable and explains the reason.

Starting a capture closes the popover. The node shows a countdown and **Stop listening**. It explains whether the flow runs and why **Send Test Event** leaves the window open. If the trigger reports `listener_unavailable`, the node shows that reason and keeps the window open.

- **Ended:** one line per outcome. A capture names the provider and says whether the event ran the flow. A cancel says "Stopped listening." A timeout says how many minutes the window listened and what to check. A failure shows the state reason the window ended with. The trigger's stored error follows only while the trigger still has that reason, so a later error never appears under an earlier failure.
- **Stopped trigger:** a window that is still open on a trigger that left `active` can no longer capture an event. The control shows the failure that the maintenance pass will record, with the trigger's state reason, instead of "Listening". A `sample_only` window on a `pending` trigger with no error is still listening, because its push source is subscribing.
- **View Events** opens the drawer on the newest event from either the node or the badge popover. The popover also offers **View sample** when a sample exists and the server has closed the window.

An ended window's outcome stays on the node for one hour after `ended_at`. The outcome of a window that the node watched while it listened stays until the node unmounts. An older outcome is hidden, so a builder who returns a week later sees an idle control, not last week's result. The badge still offers **View sample** for a retained sample.

The status lines sit in an `aria-live="polite"` region that stays mounted, so each change of state is announced once. The countdown is a `role="timer"` element outside that region, so it is not read aloud every second. The listening icon pulses only under `motion-safe`.

The control counts down on the browser's clock from `expires_at`. A window past its expiry reads as timed out before the next poll confirms it, the same rule the server applies on read.

The server's answer, not the browser's clock, picks the button. **Stop listening** shows while the server offers `stop_listening`, and **Listen for test event** shows while it offers `listen`. If the browser's clock runs ahead of the server, the status can read as timed out while **Stop listening** is still offered. The builder can then cancel a window that the server still holds open.

### Enabled switch

A trigger with the reason `listening_for_sample` is on only for the builder's window, so the node's **Enabled** switch reads as off. Turning it on calls `/enable`, which hands the trigger to its owner. The window keeps listening, and later events run.

### Badge

While a window is open on an `active` trigger, the node badge reads **Listening** in the trigger state's own style. A trigger with the reason `listening_for_sample` never reads as **Active**: it uses the **Pending** style, and reads **Pending** once its window ends and until it is disarmed. Once the trigger leaves `active`, the badge reads the trigger's state, such as **Paused**, even before the maintenance pass ends the window. The badge popover offers **Listen for test event** or **Stop listening** beside **Send Test Event**.

### Opening the sample

The badge owns the events drawer. The node body uses `triggerInspectorStore` to select the trigger and event to show. The badge closes its entry when the node unmounts, so a drawer never opens in another flow.

`useCaptureOutcome` follows the newest capture from poll to poll:

- The tab that started listening opens the drawer on the captured event. The start mutation records the capture id before the trigger list refreshes, so a capture that ends before the next poll still counts.
- Another tab that saw the window listening shows a notice instead, so a second window on the same flow is not taken over.
- A capture that ended before the page loaded does nothing.

The drawer accepts an `initialEventId`. When that event is past the loaded page, the drawer fetches it from `GET /{trigger_id}/events/{event_id}` and shows "Loading events…" until it arrives, rather than flash the newest event. If the event was purged, the drawer falls back to the newest event.

### Refusals

A refused start shows an error notice. When the 409 code is a trigger state reason, the notice uses the same words as the Listen button's tooltip. Any other code falls back to the general refusal text.

## Known limits

- An ended window is disarmed at the next source maintenance tick, so the trigger stays on for up to one poll interval after the window ends. `DELETE /capture` disarms right away.
- A trigger paused by a canvas change (`source_settings_changed`) returns as `paused`. Its reason then reads `paused`.
- A sample event still passes the policy check and the connection preflight. A denial there acts as it does for a run. A policy denial pauses the trigger, and the disarm leaves that pause alone. A connection denial moves it to `needs_reconnect`, and the disarm returns it to `restore_state` with the error kept.
- Test events and replays run during a sample-only window, as they do on a trigger that is on.
- Queued rows in an open window that the owner turns on run once the window becomes `observe`.
- While `listening_for_sample` applies, the trigger's reason does not show `listener_unavailable`. The `listen` capability still reads the listener finding, so it is blocked with `listener_unavailable`, as the start route refuses it.
- A `pending` trigger restored from `error` or `needs_reconnect` reads `config_invalid`, and blocks `listen`, until a save clears its error.

## Not covered here

- A PostgreSQL race test for two concurrent claims. The guarded update is the same shape the dispatcher's event fence uses.
- A PostgreSQL test of the lock order between cancel and enable. A unit test checks that a cancel locks the trigger before it writes the window.
- Arm and disarm tests for most transports. These have one:
  - GitHub: a real hook is created, a signed delivery is kept, a delivery claimed before the disarm is kept rather than deferred, and the cleanup pass deletes the hook.
  - Slack Events API: arming, disarming, a refused arm, and a save that breaks and fixes the configuration during a window. These tests check the trigger's state, not Slack's app registration.
  - Inbound webhook: the service and API tests.
- These transports have no sample-only arm and disarm test: Slack Socket Mode, Microsoft and Google push and poll (the providers that expand source hints), GitLab, Jira, Confluence, Salesforce, ServiceNow, Discord Gateway, Telegram, and WhatsApp.
- The Playwright tests use a stateful mock for trigger delivery. They do not contact a live provider.
