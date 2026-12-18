# Frontend surface list for triggers

Status: accepted
Owners (sign-off roles): frontend owner, release owner
Last verified: 2026-10-15 (TRG-7 list, operator, and capability API; `dead` state decision)

TRG-1 exit criterion 8. Every surface the triggers release needs, tagged with the ticket that owns it and whether it
extends something that exists or is net new. Paths are under `src/frontend/src/`. TRG-7 builds these on the TRG-2 API
without waiting for INT-8's shared connection picker (release owner decision, 2026-09-05); the interim connection
field is called out below and is swapped for the shared picker when INT-8 lands.
TRG-7 also owns the interim per-connection consent control; INT-8 owns its permanent home on the Connections page.
API prerequisite verified 2026-09-10: INT-4 [PR #14921](https://github.com/langflow-ai/langflow/pull/14921), at
`2e3225bd0ca2d7c86de9a03c6d7a35132cc9a801`, accepts and returns `allow_non_interactive` on creation/read but has no
mutation endpoint for an existing connection. INT-4 must add an authenticated, connection-owner-only update that
changes this flag without replacing credentials. B9 depends on that addition; it is not an API already available
on the release branch. Creating a replacement connection or reconnecting OAuth is not the withdrawal/recovery path.

## Naming rule for trigger components

The 1.13 palette rule is `Product: Verb Object` (`../dedicated-integrations/decisions/palette-naming.md`). Triggers
extend it rather than replace it: a trigger's display name is **`Product: On Event`** - the product as it is branded,
a colon, `On`, and the event in the provider's own noun.

| Ticket | Display name | Not |
|---|---|---|
| TRG-2 | `Schedule: On Cron` | `Cron Trigger`, `Scheduler` |
| TRG-4 | `Webhook: On Request` | `Inbound Webhook Trigger` |
| TRG-5 | `Slack: On Message`, `Slack: On Reaction` | `Slack Trigger`, `Slack Events` |
| TRG-6 | `Outlook: On Message`, `Calendar: On Event`, `OneDrive: On File Change`, `SharePoint: On File Change` | `Microsoft Graph Trigger` |
| TRG-6 | `Google Calendar: On Event`, `Google Drive: On File Change`, `Gmail: On Message` | `Google Trigger`, `Gmail Watch` |

The rule exists so a user scanning the palette can tell an action from a trigger without reading a description, and
so the two never collide alphabetically in a provider group.

## Surfaces that exist and need extension

| # | Surface | Where | Work | Ticket |
|---|---|---|---|---|
| A1 | Palette categories | `utils/styleUtils.ts` (`SIDEBAR_CATEGORIES`), `pages/FlowPage/components/flowSidebarComponent/index.tsx`, `categoryGroup.tsx` | one `triggers` category entry plus its icon; a category absent from `SIDEBAR_CATEGORIES` and `SIDEBAR_BUNDLES` is simply not rendered, so this is the minimum that makes a trigger node visible. Core triggers (schedule, inbound webhook) live in the category; provider triggers stay in their bundle groups next to that provider's actions | TRG-2 (constant), TRG-7 (behaviour) |
| A2 | Node status header | `CustomNodes/GenericNode/components/NodeStatus/index.tsx` | a trigger state badge beside the existing status, following the `HumanInputNodeBadge` pattern; must not disturb the Composio `auth` polling block that INT-8 is generalizing | TRG-7 |
| A3 | Single-trigger-per-flow gating | `flowSidebarComponent/sidebarItemsList.tsx` and its helpers | port the drop-gating from `origin/feat-native-triggers-v2`, but detect a trigger by the base-class marker TRG-2's base trigger component sets rather than by a literal class name; tooltip text moves into the locale catalogs | TRG-7 |
| A4 | Settings navigation and route | `pages/SettingsPage/index.tsx` (`sidebarNavItems`), `routes.tsx` | one nav entry `/settings/triggers` and one `<Route>`, gated on the config flag | TRG-7 |
| A5 | Query layer | `controllers/API/queries/`, `helpers/constants.ts` (`URLs`), `types.ts` | a `triggers/` query group with react-query keys and invalidation on every mutation; poll interval read from `GET /api/v1/config` (`trigger_polling_interval`, milliseconds, default 5000) rather than hard-coded | TRG-7 |
| A6 | Show-once secret dialog | the `secretKeyModal` pattern | reuse for a trigger's inbound signing secret: show once on create, copy, rotate; rotation invalidates the old secret immediately | TRG-7 behind TRG-4's API |
| A7 | Icon registry | `icons/lazyIconImports.ts`, `icons/eagerIconImports.ts` | `Gmail`, `GoogleDrive`, `Googlecalendar`, `OneDrive` and `outlook` already exist; a `Clock`-style icon covers the schedule and webhook triggers | TRG-2, TRG-7 |
| A8 | a11y harness | `tests/a11y/*.a11y.spec.ts` with baselines, repo-root `scripts/a11y/a11y_routes.json` | one static route entry plus a stateful `triggers.a11y.spec.ts`; keyboard-only paths for the badge popover, the row menu, the drawer, and the dialogs | TRG-7 |
| A9 | Playwright helpers | `tests/utils/`, `tests/core/features/composio.spec.ts` | a `trigger-mocks.ts` following `deployment-mocks.ts`; the Composio spec (injects a fake component, asserts a button state) is the template for a mocked provider-trigger test | TRG-7 |
| A10 | Connection field on a node | `components/core/parameterRenderComponent/index.tsx` | **interim**: TRG-7 renders the trigger's connection with a plain select over `GET /api/v1/connections` until INT-8's `case "connection_ref"` renderer exists, then deletes the interim field. Called out in the TRG-7 pull request so it is not mistaken for a second picker | TRG-7, then INT-8 |

## Surfaces that are net new

| # | Surface | Why nothing exists | Ticket |
|---|---|---|---|
| B1 | Trigger state badge with reason | node status today expresses `validated`, `error`, or a URL; there is no concept of a resource that is live, paused, expired, or needs reconnecting | TRG-7 |
| B2 | `/settings/triggers` table: flow, kind, provider, connection, state, transport, last event, last error, with row actions pause, resume, test, reconnect, delete | no page lists a background resource owned by a flow; `GET /api/v1/triggers` without `flow_id` now lists across flows (see API contract below) | TRG-7 |
| B3 | Operator view within B2: provider filter, bulk pause and resume, visible only to `useAuthStore.isAdmin` | no settings surface exposes cross-user background resources; `scope=all` and `POST /api/v1/triggers/bulk/{pause,resume}` now exist, superuser only | TRG-7 |
| B4 | Per-trigger event inspector: ledger rows with state, attempts, dedupe key, and a link to the run, plus event detail showing the **normalized** payload the API returns | nothing lists a delivery history; the raw provider payload is deliberately never fetched into the browser | TRG-7 |
| B5 | Replay action with lineage: confirm, post, and render the linked new row (`replay_of_event_id`) rather than implying the original re-ran | replay does not exist anywhere in the product | TRG-7 |
| B6 | Transport and latency-class label on a trigger ("push" versus "poll every N") | the self-managed-ingress decision makes the transport context-dependent, so hiding it would make poll latency read as a bug | TRG-7 |
| B7 | Signing-secret panel for inbound-webhook triggers: URL, secret show-once, rotate | `secretKeyModal` is the closest pattern but is bound to API keys | TRG-7 behind TRG-4 |
| B8 | Trigger policy state ("blocked by policy") surfaced read-only on the badge and the row | no policy state is rendered on a node today | TRG-8 |
| B9 | Explicit "Allow background runs" consent for the selected user connection, beside A10 and reachable from `needs_reconnect`; show current state and allow the connection owner to enable or withdraw it | `allow_non_interactive` is required by the resolver, but selecting a connection or enabling a trigger is not consent; TRG-7 needs this before INT-8's Connections page exists | TRG-7 interim; INT-8 permanent Connections-page control |

## Constraints the design must record

1. **Actions are server-driven.** `TriggerRead` carries `allowed_actions`, `blocked_actions` and a `reason` code;
   the frontend renders what the API allows and never re-derives permission from the trigger's state. A disabled
   row action shows its `blocked_actions` reason in the tooltip, from the locale catalog; an action in neither
   collection does not apply to that trigger and is not rendered. Vocabulary in the API contract below.
2. **Polling, not SSE.** State converges through react-query polling at the interval `GET /api/v1/config` reports
   (`trigger_polling_interval`, in milliseconds like `webhook_polling_interval`; default 5000, minimum 1000). There
   is no event stream for triggers in this release, and the Playwright assertion is "converges within one polling
   interval", not "updates instantly".
3. **The normalized payload only.** The event inspector renders what the API returns. The browser never calls a
   provider, and a thin-payload mechanism's raw notification is not exposed.
4. **One trigger node per saved canvas in wave 1.** A3's gating prevents adding a second node. The server also
   rejects flow creates, canvas updates, and imports containing multiple trigger nodes before saving them, with
   a message asking the user to remove the extra nodes. Existing canvases remain readable and repairable, but
   their triggers cannot be activated until the canvas contains at most one trigger node. This canvas constraint
   does not count historical trigger rows or limit schedules created through the API without a canvas node.
5. **i18n and a11y are review gates.** Every string lands in all seven `src/locales/*.json` catalogs (machine
   translations for the six non-English locales, as with the `#14220` precedent), and `locale-parity.test.ts` is the
   check; every new settings route ships an axe baseline.
6. **Hiding a control is presentation, not enforcement.** B3 and B8 hide operator and policy controls in React; the
   API rejects the same actions independently.
7. **Consent is per connection, explicit, and off by default.** B9 persists `allow_non_interactive` through the
   authenticated connection-update API owned by INT-4, with backend ownership enforcement. It explains that the
   permission applies to all eligible background uses of that connection, not just this trigger. Picking a
   connection, enabling a trigger, or retrying never sets it implicitly. A user who can edit a flow but does not
   own its connection cannot grant consent; show an owner-action message or let them select their own connection.
   Instance connections remain governed by policy and do not show this user-consent toggle.
8. **Missing consent has a recovery path.** Before enabling a provider trigger, show the missing permission and B9.
   If the runtime reports missing consent as `needs_reconnect`, route to B9 rather than an OAuth loop. After the
   update succeeds, re-fetch connection state and use the server-allowed resume/retry action; the backend rechecks
   credentials and policy. A failed update leaves the trigger blocked. Withdrawal takes effect on subsequent
   credential resolutions. Test default-off, opt-in and retry, withdrawal, failed save, and non-owner denial.
   TRG-7 cannot ship provider-trigger enablement without both the interim control and INT-4's update API.

## API contract for TRG-7

Verified 2026-10-15 against `src/backend/base/langflow/api/v1/triggers.py`. Every route below is in
`scripts/ci/authz_endpoint_matrix.json` (family `triggers`).

### Listing (B2, B3)

`GET /api/v1/triggers` returns `TriggerRead[]`, newest first, every row with `flow_name`.

| Query | Meaning |
|---|---|
| no `flow_id` (default) | triggers on every flow the caller can read, including shared flows when an authorization plugin supports cross-user fetch |
| `flow_id=<uuid>` | triggers on that flow; 404 when the caller cannot read it (unchanged) |
| `scope=all` | operator view: every user's triggers, each with `owner_username`; 403 unless superuser. Combines with `flow_id`, `provider`, `state` |
| `provider`, `state` | exact-match filters (`provider=slack`, `state=needs_reconnect`); core triggers (schedule, inbound webhook) have no provider |
| `limit` (1-200, default 50), `offset` | page window; there is no total count, so fetch `limit + 1` to know whether a next page exists |

In the operator view, a row on someone else's flow carries no allowed per-trigger actions: the per-trigger routes are
flow-scoped, so the operator acts on those rows through the bulk routes with `trigger_ids`.

When a cross-user authorization plugin supplies no SQL visibility prefilter, the list checks read permission in
bounded candidate batches before applying the page window. Denied rows do not consume the offset or limit.
Without cross-user fetch support, including the OSS pass-through, the fallback remains owner-scoped.

### Server-computed actions on every `TriggerRead`

| Field | Content |
|---|---|
| `allowed_actions` | actions the server accepts from this caller now, in display order |
| `blocked_actions` | `{action: reason}` for actions that apply to this trigger but are refused now; render disabled with the reason's tooltip |
| `reason` | one state reason (below) or `null` for a trigger running cleanly; the badge popover's headline. `last_error` stays the human detail |
| `admin_paused_at` | when an operator's bulk pause paused it; null once anything else changes its state |

An action in neither collection does not apply (no secret to rotate on a Slack trigger, nothing to resume on a running
one) and is not rendered. Action to route:

| Action | Route |
|---|---|
| `pause` | `POST /triggers/{id}/disable` |
| `resume` | `POST /triggers/{id}/enable` (also the "enable" of a never-enabled `pending` trigger, and the retry after B9 consent) |
| `test` | `POST /triggers/{id}/test` |
| `reconnect` | client navigation: the connection's OAuth reconnect, or B9 when the reason is `consent_required`; then `resume` |
| `replay` | `POST /triggers/{id}/replay` (the replay window is still checked per event; an expired event answers 409) |
| `delete` | `DELETE /triggers/{id}` |
| `rotate_secret` | `POST /triggers/{id}/signing-secret` (inbound webhook triggers only) |

For revoked or expired credentials, Reconnect opens Settings → Connections. After reauthorization, the trigger
shows "Ready to resume" and remains stopped until the user chooses Resume. This is a guided recovery path,
not a promise that OAuth reauthorization and trigger activation happen in one click. The consent recovery path
through B9 is separate and attempts activation after the consent update succeeds.

State reasons (`reason`, and `blocked_actions` values):

| Reason | When |
|---|---|
| `pending` | created by a canvas save, not yet enabled; or a push source still subscribing |
| `config_invalid` | `pending` with a configuration error in `last_error`, or a stopped schedule whose configuration cannot be enabled |
| `run_at_passed` | a stopped run-once schedule whose date and time has passed; it needs a later one before it can be enabled |
| `degraded` | `active`, but `last_error` reports a problem (for example a listener that cannot connect) |
| `listener_unavailable` | `active` on a mechanism only the listener process serves (a socket or a poll), while `LANGFLOW_LISTENERS_MODE` is `off` and no `langflow listeners` replica is announcing itself; outranks `degraded`. No action changes: the trigger is armed and receives events once a listener is up |
| `paused` | paused by someone with write on the flow |
| `paused_by_admin` | paused by an operator's bulk pause; the owner can still resume it |
| `node_removed` | paused because its node was removed from the canvas |
| `source_settings_changed` | a Microsoft or Google source paused because a save changed its settings; resume to resubscribe |
| `error` | `error` state; clears when the cause is fixed |
| `needs_reconnect` | the connection was revoked or expired; reconnect, then resume |
| `consent_required` | `needs_reconnect` because the connection does not allow background runs; route to B9, not OAuth |
| `expired` | `expired` state |
| `dead` | `dead` state; see below |

Caller reasons, which appear only in `blocked_actions`: `insufficient_permission` (no write, or no execute for test
and replay), `not_connection_owner` (only the trigger owner can reconnect its connection or grant consent),
`reconnect_not_needed` (the connection is healthy; shown so the disabled Reconnect explains itself). A state reason
outranks a caller reason. Test and replay are blocked while a trigger is `paused`, `expired` or `dead` because the
dispatcher retires those events without running them.

### Operator bulk pause and resume (B3)

`POST /api/v1/triggers/bulk/pause` and `POST /api/v1/triggers/bulk/resume`, superuser only (403 otherwise), body
`{"provider": "slack", "kind": "slack.message", "trigger_ids": [...], "dry_run": false}`. At least one of `provider`,
`kind` and `trigger_ids` is required (422 otherwise); together they select their intersection. `dry_run: true` returns the same answer and
changes nothing, so the confirmation dialog's counts come from the server.

The provider filter also lists the core kinds (Schedule, Webhook). They have no provider, so the page selects them
with `kind`. Both bulk buttons stay disabled, with a reason, until the operator picks an entry.

| Route | Changes | Leaves alone |
|---|---|---|
| pause | armed triggers (`active`, `error`, `needs_reconnect`): paused exactly as the owner's pause does, and marked `paused_by_admin` | `pending` (never consented to, so a resume must not arm it), already `paused`, `expired`, `dead`, and a run-once schedule that already ran |
| resume | triggers still held by an operator's pause: enabled exactly as the owner's resume does | anything the owner paused, including an operator-paused trigger the owner then paused again |

The response is `{action, dry_run, matched, changed, unchanged, failed, owners}`: every matched id lands in exactly
one of `changed`, `unchanged`, or `failed` (`{trigger_id, detail}`), and `owners` counts distinct owners of the
changed triggers. Each trigger commits on its own with its audit row (`trigger:admin_pause`, `trigger:admin_resume`,
naming the operator), independently of `AUTHZ_AUDIT_ENABLED` and `AUTHZ_AUDIT_DURABLE`. Audit staging or persistence
failure rolls back that trigger's change and is reported in `failed`, while earlier commits remain in place. A resume the
server refuses releases the operator's hold and leaves the trigger paused with the reason in `last_error`. That release
commits with an audit row recording `outcome=enable_refused` and the refusal reason. A push
source whose subscription fails records that failure on the trigger, as the owner's own resume would. Each row is
re-read under a lock just before it changes, so an owner acting during the batch is seen rather than overwritten.

The owner may resume an operator-paused trigger at any time; the marker exists so the owner sees who paused it and so
the operator's resume never re-arms what an owner chose to pause. Any move out of `paused` clears the marker, and
removing the trigger's node hands the pause to the owner (`node_removed`), so a bulk resume never re-arms a trigger
whose node is gone.

### How `dead` surfaces

`dead` is the seventh trigger state and is not one of the six badge states. Decision: render it with the **Error**
badge treatment and the `dead` reason, never as a seventh badge. Copy says the trigger stopped permanently and cannot
be resumed, and that deleting it and adding the node again creates a fresh trigger. The server enforces the rest:
`delete` is the only allowed action; `resume`, `test` and `replay` are blocked with `dead`; `pause` does not apply.
The settings table's state filter groups `dead` with `error` under "Needs attention", and the event inspector stays
readable so the ledger history explains what happened. No 1.13 code path moves a trigger to `dead` (the ledger's
dead-letter state is a per-event state, shown in the event inspector), so this is a guard for a terminal state the
contract reserves, not a common case. Nothing sets trigger-level `expired` today either: a removed subscription is
resubscribed while the trigger stays `active`, and an unusable connection moves it to `needs_reconnect`.

## QA scope and known limitations

[QA acceptance checks](qa-acceptance.md) cover the canvas constraint, explicit recovery, action visibility,
rejected-delivery diagnostics, and the boundary between frontend checks and full deployment validation.

The event inspector contains accepted ledger events. A webhook request rejected during authentication is not
a failed flow run and does not appear there. Operators can inspect rejection reasons through the superuser audit
API when authorization auditing is enabled. Some provider rejections happen before a trusted trigger or owner
can be identified, so registration-wide audit rows cannot be shown as one owner's delivery history. Reliable
owner-visible rejection diagnostics remain follow-up work.

TRG-7 covers the core frontend and reader/writer presentation with an authorization plugin that supports shared
flows. OSS-only testing cannot prove those plugin permissions. The complete source and deployment matrix,
including Desktop and hosted runtime behavior, belongs to TRG-8. Mocked capability tests verify UI behavior.
They do not replace a live plugin check or runtime validation.

## MVP versus defer

MVP for this release: A1 to A10, B1, B2, B4, B5, B6, B7, B9.
Defer: B3 to a follow-up if the operator view needs more than a filter and a bulk toggle; B8 until TRG-8's policy
field exists.

## Sign-off

| Role | Name | Date | PR |
|------|------|------|----|
| frontend owner | | | |
| release owner | Eric Hare | 2026-09-05 | #14911 |
