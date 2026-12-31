# Trigger event capture

A builder can listen for one real event on a trigger while building its flow. The first real event the trigger runs inside a listening window becomes the trigger's sample, so the builder can inspect the fields a provider actually sends instead of the synthetic body of a test event.

This note covers the backend: the capture table, four routes, the dispatcher hook, and the capability answers. The node and drawer controls ship separately. Listening on a trigger that is not on, called sample-only mode, is not part of this change.

## Behavior

A capture is a listening window on one trigger. The window opens in `observe` mode, which requires the trigger to be on (`active`). Observe mode never changes delivery. The event that becomes the sample runs the flow exactly as it would have without the capture. Nothing is held back, consumed, or run twice.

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

The maintenance pass runs first in the dispatcher's source-maintenance tick. Reads report an open window past its expiry as `timed_out` before that pass records it. A client never counts below zero, even when no instance runs the dispatcher.

The default timeout is 600 seconds. A client may choose 60 to 1,800 seconds.

## API

All routes live under `/api/v1/triggers` and use the existing trigger route guards. Each route checks its own flow action. A caller with no access to the flow gets 404. A caller who can read the flow but not write it gets 403 on start and cancel.

| Route | Permission | Behavior |
|---|---|---|
| `POST /{trigger_id}/capture` | Flow write | Opens a window and answers 201, or returns the open one with 200. The body is optional: `{"timeout_s": 600}`. Audits `trigger:listen_start` when it opens a window. |
| `GET /{trigger_id}/capture` | Flow read | The newest capture, open or ended, with the captured event embedded as `event`. Answers 404 when the trigger has never listened. |
| `DELETE /{trigger_id}/capture` | Flow write | Stops listening. Answers 204 whether or not a window was open. Audits `trigger:listen_cancel` only when it ended a window. |
| `GET /{trigger_id}/events/{event_id}` | Flow read | One ledger row, scoped to its trigger. Lets a client open a sample that is past the first page of events. An event of another trigger is 404. |

Starting and canceling need flow write rather than execute, because neither runs the flow.

A start that the trigger cannot serve answers 409 with `{"code", "message"}`, through the same `refusal_detail` the enable route uses. On a kind that can listen, the code matches `blocked_actions.listen` on the trigger's read. For a trigger that waits on a reconnect, the route reads the connection the same way the read does, so a repaired connection answers `ready_to_resume`, not `needs_reconnect`.

| Code | When |
|---|---|
| `listen_unsupported` | A `schedule` or `listener_selftest` trigger. Neither receives provider events. The message suggests a test event instead. |
| `pending`, `paused`, `source_settings_changed`, `ready_to_resume` | The trigger is not on. The message asks the builder to turn it on. |
| `paused_by_admin`, `node_removed`, `config_invalid`, `needs_reconnect`, `consent_required`, `error`, `expired`, `dead` | The trigger's own state reason. |
| `listener_unavailable` | The trigger is fed only by `langflow listeners`, and no listener process serves this database. The window could only time out. |

Every trigger read (`TriggerRead`) also carries two new fields, filled with one batched query per page:

- `capture`: the newest capture, open or ended, as `TriggerCaptureRead`.
- `sample_event_id`: the event of the newest `captured` capture whose ledger row still exists.

## Capabilities

`TriggerAction` gains `listen` and `stop_listening`. Both follow the existing allowed, blocked, or absent vocabulary:

- Absent for `schedule` and `listener_selftest` kinds, as `rotate_secret` is absent for every kind except the inbound webhook.
- `listen` is allowed on an `active` trigger for a caller with flow write.
- `listen` is blocked with the trigger's state reason when it is not `active`. A state reason outranks a caller reason, as it does for the other actions.
- `listen` is blocked with `listener_unavailable` when no listener process serves a listener-fed trigger.
- `stop_listening` replaces `listen` while a window is open. It stays available after the trigger stops, because canceling only ends the window.

`TriggerReason` gains `listen_unsupported`. It is used only as a refusal code for a start on a kind that cannot listen, never as a capability reason.

## Data model

Revision `7ef5ddc25726` adds the `trigger_capture` table:

| Column | Notes |
|---|---|
| `id` | Primary key |
| `trigger_id` | Cascades with the trigger |
| `started_by_user_id` | Set to null when that user is removed or erased |
| `mode` | `observe` or `sample_only`. Only `observe` is written today. |
| `state` | `listening`, `captured`, `canceled`, `timed_out`, or `failed` |
| `started_at` | Database clock, the same clock that stamps a ledger row's `created_at` |
| `expires_at`, `ended_at` | Window bounds |
| `disarmed_at`, `restore_state` | Reserved for sample-only mode. Unused today. |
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

## Not covered here

- Sample-only mode, which arms a `pending` or `paused` trigger for the window without running the flow.
- The node control, the countdown, and the events drawer selection.
- A PostgreSQL race test for two concurrent claims. The guarded update is the same shape the dispatcher's event fence uses.
