# Adding a trigger provider

Installed integration bundles can supply server trigger hooks through the
`langflow.trigger_providers` entry point group. The entry point name is the
provider id. Its distribution must already own that provider's validated
integration manifest and loaded components. Conflicting registrations are
unavailable. Removing or reloading a bundle invalidates its runtime hooks.

The standalone listener loads installed distributions declaring this entry
point before registering adapters. It uses the normal extension validator for
manifest, catalog, and component ownership, and skips invalid bundles. It does
not load unrelated bundles or build component palette templates. Poll adapters
check the currently loaded kind's declared polling mechanism on every pass;
an unloaded provider or a direct webhook cannot enter polling.

```toml
[project.entry-points."langflow.trigger_providers"]
example = "langflow.services.triggers.providers.example.runtime:PROVIDER"
```

The entry point exports a `TriggerProvider` instance from
`langflow.services.triggers.providers.registry`. Server hooks can live in the
backend or in a bundle module imported only by the server. Standalone bundle
imports and component tests must continue to work without `langflow-base`.

```python
from langflow.services.triggers.providers.registry import TriggerKind, TriggerProvider

PROVIDER = TriggerProvider(
    provider_id="example",
    bundle="example",
    kinds=(
        TriggerKind(
            kind="example.item",
            component="ExampleOnItemTriggerComponent",
            display_name="Example On Item",
            config_fields=("connection", "repository", "delivery_mode"),
            identity="service",
            push_mechanism="example.webhook",
        ),
    ),
    normalize_config=normalize_config,
    verify=verify_delivery,
    provision=provision_webhook,
    revoke=revoke_webhook,
    validate_manual_credential=validate_token,
    api_origins=("https://api.example.com",),
)
```

The component must be present in both the loaded bundle and its capability
catalog. Its provider and mechanisms must use the provider's own namespace.
Configuration fields cannot contain credentials. Components use
`BaseTriggerComponent` and `ConnectionRefInput`. The server owns connection
selection, identity, scopes, background consent, policy, state, and execution.

## Hook contracts

`prepare(session, trigger)` runs inside the enable transaction after shared
authorization and mechanism selection. It can reserve a durable account-wide
receiver claim using already verified connection metadata. Keep this callback
limited to database work. Resolving credentials through the database resolver
opens another transaction and can deadlock the enable writer on SQLite.
Credential resolution and remote provisioning belong after enable commits.
Remote admission claims must stay `pending` until provisioning succeeds;
poll-only receiver claims can be `active` once admission completes. Repeated
preparation must preserve an already completed subscription.

`normalize_config(kind, raw)` validates the declared nonsecret canvas fields and
returns a dictionary containing only those fields. `collect(trigger, lease)`
returns the existing `SourceRound` model. Each canonical item has `provider`,
`resource`, `id`, `version`, and `data` fields. Optional `deleted` and
`session_key` fields preserve deletion and conversation semantics. The shared
validator requires nonempty string identities, limited to 32 characters for
`provider`, 512 for `resource` and `id`, and 255 for `version`. `data` must be a
JSON object, and the entire record must contain JSON-compatible values.
Ingress and collectors reject the complete batch before durable writes when
any item violates this contract. The shared
runtime binds the result to its original connection, cursor, mechanism, and
configuration before atomically committing events and the new cursor.

`provision(session, trigger)` returns a `TriggerSubscription` or `None`.
The shared runtime reuses an active subscription on the same connection.
Pending or failed setup still calls the hook. A provider may have created a
remote webhook before a lost response or process exit prevented Langflow from
saving its ID. The hook must find that existing webhook by its stable callback
identity before retrying creation.
`renew(session, subscription)` returns the provider's new expiration.
`revoke(cleanup_task, lease)` deletes the remote subscription. Cleanup intents
survive local pause and deletion. Nonexpiring remote hooks use
`upsert_subscription(..., expires_at=None)` and have no automatic renewal.

Push sources advertise an operator-configured public HTTPS origin through
`LANGFLOW_TRIGGER_INGRESS_ORIGIN`. An existing OAuth callback origin is also
usable. Each trigger gets its own encrypted signing secret. Provisioning can
decrypt that secret internally and use `source_ingress_url(session, trigger)`.
API reads and flow exports do not expose the signing secret.

`verify(request, secrets, tolerance_s=...)` is a pure synchronous function.
It returns `Verified` after checking the provider's actual proof and resource
filters. `IngressSecrets` includes the internal signing secret, `target_kind`,
and nonsecret `target_config`. A provider can supply
`ingress_secrets(session, trigger)` when its provider requires other internal
verification material. Verifiers receive no session or HTTP client.
`target_config` is the exact persisted configuration snapshot used when
committing canonical items. Treat it as read-only and keep provider metadata
in the other internal verification fields.

Ordinary verified payloads go directly to the durable event ledger. Providers
with change-feed wakeups set `ingress_is_hint=True` and supply a collector.
Providers can instead return `Verified.source_items` to share canonical item
deduplication with polling. An empty tuple accepts an ignored notification
without starting a flow. Pure push sources with no collector never enter
periodic source polling.

`verify_get` handles provider verification challenges through the same bounded
target and proof checks. A GET must return a verified handshake and cannot
enqueue an event. Signed POST handshakes also use `Verified.handshake`.
Provider-specific acknowledgments can set `response_body`,
`response_media_type`, and `response_status`. They are returned only after the
ledger commits. Responses are bounded to 4 KiB and status 200, 202, or 204.
Acknowledgments and handshakes allow only `application/json` or `text/plain`.
Acknowledgment credentials must never be included in the event payload.

`listener_factory` and `listener_mechanism` on a kind install a custom adapter
using the existing `ListenerAdapter` and `ListenerContext` contracts. Polling
change-feed collectors can use `poll_mechanism` and the shared polling adapter.
All listener sources retain per-connection ownership leases.

## Shared receivers

Some providers accept only one callback address per account, while several
triggers can listen to that account. A provider shares one receiver among
those triggers with two optional hooks, `shared_ingress` and `release`.
Providers without them keep the per-trigger behavior described above. The code
lives in `services/triggers/ingress/shared.py`, the shared branch of
`api/v1/trigger_ingress.py`, and `services/triggers/subscriptions.py`.

### Deliveries

When a provider supplies `shared_ingress(session, request, public_id)`, every
delivery to `/api/v1/triggers/ingress/{provider}/{public_id}` goes to that hook
instead of resolving one trigger by public ID. The route reads the bounded body
first and passes it in `request`, an `IngressRequest`. The hook must verify the
delivery before it reads the database, then find the receiver that the public
ID names. It returns one of the following:

- `SharedDelivery(receiver=..., handshake=...)` for a verification handshake.
  A GET must return a handshake, and a handshake carries no routes.
- `SharedDelivery(receiver=..., routes=...)` for an event. The route awaits
  `routes(session)` after it charges the receiver's rate-limit budget. The
  callback returns one `SharedRoute` per member trigger, with that member's
  canonical items and the configuration and connection ID the provider read.
- `None` when no receiver uses that address.

To refuse a delivery, raise `IngressRejected`. A refusal, an unknown address, a
malformed `SharedDelivery`, and a hook exception all answer the same `404`.
Their audit rows spend only the client's probing budget, as on the Slack app
route. `receiver` is the receiver's stable, nonsecret key. It names the
per-receiver budget, which uses `trigger_ingress_rate_limit_per_minute` and is
charged only for deliveries that verified, handshakes included.

The route validates every route before it writes anything. Items must follow
the canonical item contract and name the same provider. A route can write only
to a trigger of the same provider that is armed on its kind's push mechanism.
The route locks each member's row before it checks the member, then appends its
items through `append_and_advance` with that member's expected configuration.
A member that was deleted, or whose configuration, connection, or state changed
after the provider read it, is skipped, and the other members still receive the
delivery. The connection check also compares a `None` connection ID, so a member
rebound to another account under the same connection handle is skipped too.
The route commits once for every member, then audits and acknowledges with
`response_body`, `response_media_type`, and `response_status`. Those fields
have the same bounds as `Verified`, and they are checked on a handshake too.
A storage failure rolls back every member and answers `404`. The core does not
schedule a retry. A repeat reaches the members only if the sender retries a
`404`, and the canonical dedupe keys then collapse it for each member. Before
you adopt the hooks, confirm that your provider's sender retries a failed
delivery and does not treat `404` as final.

Members do not get their own savepoints. On SQLite, a savepoint opened before
the transaction's first write starts the transaction itself, and releasing it
commits. An early member would then be durable even when a later member failed.
The route appends members in trigger ID order, whatever order the provider
lists them in, so two deliveries to one receiver lock members in the same order
and cannot deadlock on each other.

The audit row uses `trigger_ingress:{provider}` as its object. Its details hold
the receiver, the public ID, the matched, created, and skipped counts, and up
to 20 matched and skipped trigger IDs.

### Leaving a shared receiver

`release(session, subscription, trigger)` runs before a leaving trigger's
subscription is retired. Every retirement path calls it: pause, node removal,
reconnect, flow and user deletion, connection revocation and deletion, the
sweep of connections that became unusable, and the compensation that runs when
a pause races provisioning. Revoking or deleting a connection disarms its
triggers at once for every sharing provider, because a deleted connection
clears its triggers' binding and the sweep could no longer find them.

Return `True` when another member took the subscription over. Before returning
`True`, set the row's `trigger_id` to the new holder, and its `connection_id`
too when the provider uses one. The row then stays live, no cleanup intent is
queued, and the subscription revoke audit does not count it. If the row still names the leaving trigger, the core logs a warning
and treats the answer as `False`, because a deletion would otherwise remove the
live row with no cleanup and strand the remote callback. Return `False` to
retire the row as before: queue remote cleanup and mark it `expired`. Keep this
hook limited to database work.

When the leaving trigger holds no live row of its own, `release` runs once with
`subscription=None`. Use that call to lock the shared receiver row, so
concurrent leaves are serialized, and to replace a holder that is no longer
live. To retire the receiver from inside `release`, call
`retire_subscription(session, row, trigger=None)`. Passing `None` skips the
release step. A receiver retired that way is counted and audited as a revoke
for the leaving trigger.

`release` receives the trigger as it is stored when it leaves. A reconcile that
edits an active trigger applies the new configuration and connection before
the trigger leaves, so the hook sees the new binding. Locate the receiver from
the subscription row or from the provider's own settings, not from the
trigger's configuration. WhatsApp has one receiver per server, so it is not
affected.

When a pause races provisioning and the provider answered with a receiver that
another member holds, `release` runs with `subscription=None`, and that row is
neither handed on nor retired. For a row the paused trigger holds, `release`
runs in a savepoint. If it raises, the row is retired with remote cleanup, as
before receivers were shared, so what provisioning created remotely is not
lost with a rolled-back transaction. When a `release` call in the sweep of
unusable connections raises, the sweep rolls back and runs again on the next
renewal pass. Due subscriptions are still renewed.

A trigger can leave without holding the row. The sweep of unusable connections
therefore also finds active and pending triggers of sharing providers by their
own connection. Each one leaves through the same step as a pause, so `release`
runs for it, and it is set to `needs_reconnect`, as the holder is. Providers
without `release` are not affected.

A member that joins another trigger's receiver owns no subscription row, so
the row cannot show that its enable was interrupted. For a provider with
`release`, `mark_interrupted_activations` also accepts a `pending` push trigger
that has a signing secret and no `last_error`, once the trigger lease TTL has
passed. It marks that trigger `error` with "Source activation was interrupted.
Enable the trigger to retry." Enabling a push source mints the signing secret
and saving a flow never does, so a trigger that was only saved stays `pending`.

#### Lock order

Every path takes trigger locks before receiver locks:

1. Where the core changes a leaving trigger, it locks that trigger with
   `lock_trigger` before `release` runs. A path that makes several triggers
   leave locks all of them first, in trigger ID order. The deletion of a batch
   and the sweep of unusable connections both do this.
2. `release` then locks the shared receiver row, as the first thing it does.
3. A handoff writes the row's `trigger_id`. Its foreign key check takes a
   key-share lock on the new holder's trigger row.

`lock_trigger` takes `FOR NO KEY UPDATE` on PostgreSQL. It serializes lifecycle
changes to one trigger but does not block the key-share lock in step 3. Two
members that leave one receiver at once therefore queue on the receiver row
instead of deadlocking: the first hands the receiver on and commits, and the
second then sees itself as the holder and hands it on again or retires it. A
`release` hook must not lock another trigger row, because it already holds
the receiver lock.

Deleting triggers, whether one trigger, a flow's triggers, or a user's
triggers, first locks every trigger in the batch in trigger ID order, paused
ones included, so a concurrent enable waits for the delete. It then moves every
active or pending trigger in the batch to `paused`.
A `release` hook that hands the receiver only to active or pending members
therefore never picks a trigger that is about to be deleted. When the whole
membership leaves, the last `release` retires the receiver. If a live row still
names a trigger in the batch after every `release` has run, the core retires it
before the delete, as a pause would. Its remote callback is then reset or
queued for cleanup instead of being stranded.

## Connection authentication

An installed provider's `validate_manual_credential(payload, context=...)` must
validate an entered token and return a `ConnectionCreate` with the actual
executing identity and grants. It cannot change the provider, handle,
ownership, or the user's background consent. The catalog advertises token
profiles only when the manifest declares an applicable `api_key` profile and
the provider supplies this validator. The Connections dialog then supports
token entry without an OAuth registration.

Providers whose pasted tokens expire set `manual_token_requires_expiry=True`.
The catalog exposes `requires_expiry` on those manual profiles. The dialog asks
for a future expiration in the user's local time zone and sends UTC ISO
`credentials.expires_at`; the server requires a future, timezone-aware value.
Closing the dialog or switching providers clears the entered expiration.

API permissions that are not OAuth scopes must not become invented OAuth
scope grants. The provider still enforces its real permissions on each API
request. Tokens that expire need an explicit expiration and a documented
renewal path. Direct token entry does not imply automatic refresh. The current
manual connection API requires deleting and recreating the same handle to
replace a token, followed by saving and re-enabling its source nodes.

Providers with delegated OAuth supply `TriggerProvider.oauth` as an
`OAuthAdapter` from `langflow.services.connection.oauth.adapter`. It declares
registration validation, endpoint resolution, explicit HTTPS origins,
authorization parameters, PKCE support, form or JSON encoding, and token
response parsing. The broker retains state verification, token encryption,
refresh locking, rotation, and consent checks. Unknown OAuth providers fail
closed. Provider endpoints never fall back to Slack.

`SourceHTTP` accepts extended provider origins only from the runtime's explicit
`api_origins` tuple. Absolute continuation URLs stay on that same origin and
redirects are refused. Tenant-specific API and OAuth origins must come from
operator configuration, never from flow inputs or provider response URLs.

## Packaging and verification

Each provider PR owns its bundle directory, provider server module, fixtures,
and focused tests. Register the bundle's bounded root dependency, workspace
membership, and uv source in `pyproject.toml`, then regenerate `uv.lock` so the
full distribution installs it. The final integration change reconciles selected
profiles in `scripts/ci/bundle_profiles.json` and their generated locks after
the provider packages are combined. Run the profile generator through
`uv run python scripts/ci/manage_bundle_profiles.py --help` before choosing the
appropriate lock commands. Generated catalogs and indexes must come from the
repository's bundle tooling rather than hand edits.

Every provider needs packaging validation, backend-free imports, real recorded
signature and payload fixtures, connection failure and identity tests,
owner-scoped reconciliation and activation, redelivery deduplication,
background execution, and durable subscription cleanup. Local fixtures do not
prove live provider registration or a production account's permissions.
