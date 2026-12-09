# WhatsApp shared receiver

Meta accepts one callback override for each app and WhatsApp Business Account
(WABA). Earlier releases let one WhatsApp trigger own that callback, so a
second WhatsApp trigger could not be enabled. All of an owner's WhatsApp
triggers now share one receiver. Each delivery is verified once and routed to
every member trigger that wants it.

Saved flows keep working. A saved `whatsapp.event` trigger receives the same
items as before, and its first enable still installs the override with Meta.
One difference is recorded under [Deliveries](#deliveries): a malformed text
message is now skipped instead of refusing the batch.

Saving a flow never arms its trigger. A WhatsApp trigger that was saved but
never enabled does not receive events and cannot inherit the receiver.

The code lives in `services/triggers/providers/whatsapp/`:

- `events.py` verifies and parses a batch (`parse_batch`), then routes it to
  one trigger (`route`).
- `receiver.py` finds the receiver and its members, and implements the
  `shared_ingress` and `release` hooks described in
  [trigger-provider-runtime.md](./trigger-provider-runtime.md#shared-receivers).
- `lifecycle.py` claims, joins, and installs the receiver, and cleans it up.

## The receiver

The receiver is one `trigger_subscription` row with the key
`waba:{app_id}:{waba_id}`. The table's unique key on provider and key keeps it
to one live row.

- `trigger_id` is the holder: the trigger whose connection installed Meta's
  override and later resets it. The holder is also a member.
- `provider_state["callback_url"]` is the address Meta posts to. It names the
  public ID of the trigger that claimed the receiver, and it does not change
  while the row is live, even when another member becomes the holder.
- `client_state_digest` is the digest of the verify token Meta was given. Rows
  saved by earlier releases have none. For those rows, the holder's signing
  secret stands in until a handoff copies its digest onto the row.

Members are not stored. Every delivery, join, and leave reads them. A member
is a WhatsApp trigger that meets all of the following conditions:

- It belongs to the holder's owner.
- Its owner enabled it. Its state is `active`, or it is `pending` with a
  signing secret and no `last_error`, which means an enable is in progress.
  Saving a flow creates a `pending` trigger with no signing secret, so a
  trigger that was only saved is not a member.
- It is armed on the `whatsapp.webhook` mechanism.
- Its own connection is ready, allows background use, belongs to the trigger's
  owner, uses the service identity, and matches the server's app, WABA, and
  phone.

## Deliveries

Every request to `/api/v1/triggers/ingress/whatsapp/{public_id}` goes to the
shared hook. Only the receiver's address is accepted. A member's own public ID
answers `404`, like an unknown address.

- **Verification GET.** The hook checks the request's shape before it reads
  the database. It then compares the verify token with the receiver's digest,
  and echoes the challenge. The receiver reads its row without a lock, because
  Meta sends this request while the install still holds the row. When no
  member can use the receiver, such as after every member's connection is
  revoked, the GET is refused.
- **Event POST.** The hook checks Meta's signature with the server's app
  secret and parses the batch before it reads the database. The parse applies
  no trigger's settings. A malformed envelope, a row without a valid ID or
  timestamp, or a batch over 256 rows rejects the whole batch. Then each
  member takes the items its kind and settings select.

A text message whose body is missing, is not a string, or is longer than 4,096
characters is skipped, like a message type that no trigger takes. Earlier
releases skipped that row only for a trigger with `receive_messages` off, and
refused the whole batch otherwise. Under a shared receiver, that refusal would
drop every member's items, including the statuses of a statuses-only trigger,
and Meta's retries would fail the same way. So the row is skipped for every
trigger, and the rest of the batch is delivered.

| Kind | Items it receives |
|---|---|
| `whatsapp.event` | Messages when `receive_messages` is on (the default), and statuses when `receive_statuses` is on (off by default). |
| `whatsapp.message.received` | Inbound text messages. |
| `whatsapp.message.sent`, `.delivered`, `.read`, `.failed`, `.deleted` | Status updates with that status. |

The event-specific triggers are described in
[whatsapp-event-triggers.md](./whatsapp-event-triggers.md).

Every kind applies the trigger's `allowed_senders` list to the customer's
number. An item from a number that the list leaves out is still recorded,
without its text, as a skipped event with the reason `sender_not_allowed`.

Each member dedupes its own items, so a retried batch creates no new events.
A delivery that reaches no member still answers `200`.

## Joining

`prepare` runs inside the enable transaction and never calls Meta.

- With no live receiver, the trigger claims it. The new row is `pending` and
  stores the trigger's verify token digest.
- With a live receiver of the same owner, the trigger joins. Nothing changes.
- A trigger of another owner is refused with "This app/WABA already has a
  receiver. One WhatsApp trigger may own it."
- When a pending receiver's holder is no longer enabled, because its setup
  failed, the joining trigger takes it over in `prepare`. It becomes the
  holder and its verify token digest replaces the old one. The takeover
  happens before the install because Meta checks the token against the
  committed row during the install.

`provision` runs after the enable commits.

- The holder installs the override once, at the receiver's stored address,
  with its own signing secret as the verify token. An already active receiver
  is returned unchanged.
- A member checks its own credential with Meta, but does not change the
  override. It returns no row, so compensation for a failed or raced enable
  never retires a receiver that other members still use.
- A member that enables while the holder is still installing is refused with
  "Receiver setup is still running. Resume again shortly."

## Leaving

Pause, deletion, node removal, reconnect, and connection revocation all call
`release` before a subscription is retired. `release` locks the receiver row
first and then reads the members again, so concurrent leaves are serialized.

- When the holder leaves, the oldest other member becomes the holder. The
  row's `trigger_id` and `connection_id` move to that member, and a
  `trigger_subscription:handoff` audit row records the previous holder. Meta
  is not called. A member whose enable is still in progress can become the
  holder, so the receiver is not retired under it.
- When another member leaves, nothing changes while the holder is enabled.
  When the holder is no longer enabled, the receiver moves to a remaining
  member.
- When the last member leaves, the receiver is retired and its cleanup is
  queued, as for a single trigger before. If the holder's connection can no
  longer be used, cleanup uses the leaving member's connection instead.

A trigger of another owner never changes the receiver.

Before a new claim, `finish_pending_cleanup` retries the owner's pending
cleanup for this receiver. It accepts a cleanup left by any WhatsApp trigger,
of any kind, whose stored address uses this deployment's ingress origin and
path. After a handoff, that address names an earlier holder's public ID.

## Interrupted enables

An enable commits `pending` before any call to Meta, then activation moves the
trigger to `active`. If the process stops in between, maintenance marks the
trigger `error` with "Source activation was interrupted. Enable the trigger to
retry." once the trigger lease TTL passes. A holder is found through its own
subscription row. A member owns no row, so for a provider that shares
receivers, `mark_interrupted_activations` also accepts a pending trigger with a
signing secret, which only an enable mints. A trigger that was only saved is
never marked.

## Origin changes

The stored address does not follow a change to `trigger_ingress_origin`. A
trigger that joins or installs a receiver whose address uses another origin is
refused with "Pause all WhatsApp triggers and let receiver cleanup finish
before changing the ingress origin."

## Ingress address

`GET /api/v1/triggers/{trigger_id}/ingress` returns the receiver's address and
its public ID for every WhatsApp trigger whose owner holds the receiver. A
trigger without a live receiver, or whose owner does not hold it, reports its
own address, as before.

## Kind-agnostic checks

Two checks that named `whatsapp.event` now apply to every WhatsApp kind:

- A pending WhatsApp trigger without a signing secret reports
  `ready_to_resume`.
- The event list shows safe WhatsApp guidance for a failed run of any
  WhatsApp trigger.

## User guide

The **Share the receiver** section of
[WhatsApp Business components](../docs/Components/bundles-whatsapp.mdx#share-the-receiver)
describes this behavior for flow builders. Its recovery table covers the
refusals in [Joining](#joining) and [Origin changes](#origin-changes).

## Tests

- `tests/unit/services/triggers/providers/whatsapp/test_events.py` covers
  parsing and routing for every kind. It pins the combined trigger's items to
  results recorded from the previous verifier, including a statuses-only
  trigger and a malformed text message.
- `test_lifecycle.py` in the same folder covers join, handoff, last-member
  cleanup, takeover, the setup-running refusal, origin changes, a receiver
  without a stored digest, a rotated signing secret, a token that no longer
  matches the reservation, cleanup with the leaving member's connection, and
  another owner. It also checks that triggers that were only saved, refused,
  or armed on another mechanism neither receive nor inherit the receiver.
- `test_runtime.py` in the same folder enables saved triggers in three flows
  through the real routes. It checks shared delivery, dedupe, a paused member,
  handoff and its audit row when the holder's flow is deleted, and cleanup
  when the last flow is deleted. Other tests there cover a saved trigger that
  was never enabled, an interrupted member enable, a refused trigger's ingress
  address, and resuming cleanup left after a handoff.
- `tests/integration/triggers/test_whatsapp_callback_lock.py` proves two
  things on PostgreSQL. Verification reads the receiver while provisioning
  holds its lock. A holder and a member that leave at once retire the receiver
  exactly once and never hand it to each other. The tests run only when
  `LANGFLOW_TEST_DATABASE_URI` names a `postgresql+psycopg://` database.
