# WhatsApp event triggers

The WhatsApp bundle adds one trigger for each WhatsApp event: a received text
message and the sent, delivered, read, failed, and deleted delivery statuses.
Each trigger receives only its own event type, and its outputs fit that
event. All of them use the shared receiver described in
[whatsapp-shared-receiver.md](./whatsapp-shared-receiver.md), so an owner can
enable several WhatsApp triggers at once.

The combined trigger, **WhatsApp: On Message or Status**, is unchanged.

## Triggers

| Component class | Kind | Palette name | Outputs |
|---|---|---|---|
| `WhatsAppOnMessageReceivedTriggerComponent` | `whatsapp.message.received` | WhatsApp: On Message Received | Event, Message |
| `WhatsAppOnMessageSentTriggerComponent` | `whatsapp.message.sent` | WhatsApp: On Message Sent | Event, Status |
| `WhatsAppOnMessageDeliveredTriggerComponent` | `whatsapp.message.delivered` | WhatsApp: On Message Delivered | Event, Status |
| `WhatsAppOnMessageReadTriggerComponent` | `whatsapp.message.read` | WhatsApp: On Message Read | Event, Status |
| `WhatsAppOnMessageFailedTriggerComponent` | `whatsapp.message.failed` | WhatsApp: On Message Failed | Event, Failure, Error Text |
| `WhatsAppOnMessageDeletedTriggerComponent` | `whatsapp.message.deleted` | WhatsApp: On Message Deleted | Event, Status |

Saved flows find components by class name, so these names must never change.

The classes share two base classes in `lfx_whatsapp/_triggers.py`:
`WhatsAppEventTriggerComponent` for every event trigger, and
`WhatsAppStatusTriggerComponent` for the five status triggers. The module sits
outside `components/whatsapp`, so the bundle loader does not list the base
classes in the palette.

## Settings

Each event trigger stores three settings:

- `connection`: the owner's WhatsApp connection.
- `allowed_senders`: an optional list of customer numbers. A status trigger
  labels this list **Allowed Recipient Numbers**, because a status describes a
  message that the business sent. The stored field keeps the combined
  trigger's name.
- `delivery_mode`: hidden. It is always `push`.

The trigger's kind selects its items, so the event triggers have no
`receive_messages` or `receive_statuses` switch. `normalize_config` in
`services/triggers/providers/whatsapp/config.py` refuses either switch, any
other field, a delivery mode other than push, and a connection of another
provider. The combined trigger's settings normalize exactly as before.

## Outputs

- **Event** is the firing event, with the same normalized payload the combined
  trigger produces. **WhatsApp: Reply to Message** and the Events list read it
  unchanged.
- **Message**, on the received trigger, holds the message text and the
  conversation session ID `whatsapp:{waba}:{phone}:{sender}`.
- **Status** holds the message ID, the recipient, the status, and its
  timestamp.
- **Failure**, on the failed trigger, holds the message ID, the recipient,
  Langflow's safe delivery guidance in `delivery_error`, and Meta's numeric
  `delivery_error_code` when Meta sent one. Meta's own error text is never
  kept.
- **Error Text**, on the failed trigger, is the delivery guidance as a
  message in the recipient's conversation session.

Every output except Event reads only its trigger's own event type. A manual
run yields empty outputs. A rehearsal with a pasted event of another type
leaves every output but Event empty, and the node status says the event is
not this trigger's type.

## Several flows for one delivery

One trigger is allowed per flow, so each event trigger lives in its own flow.
One delivery starts a separate flow for every trigger that wants an item from
it. A combined trigger with messages turned on and a received trigger both run
for the same inbound message, so both flows can reply. The received trigger's
description says to reply from only one of them.

A status trigger can also start its own flow again. Every message the
business sends reports its own statuses, so a flow on the sent or delivered
trigger that sends a WhatsApp message, such as a template or a note to an
operator, runs again for that message, and again for every message it sends
after that. A flow on the read trigger runs again each time a recipient reads
what it sent. A flow on the failed trigger runs again when its resend fails
too, as a text resend does while the 24-hour reply window is closed. Only the
trigger ingress rate limit, `trigger_ingress_rate_limit_per_minute`, bounds
the loop, and Meta bills template messages. The shared receiver charges that
limit as one budget keyed by provider and receiver, so a loop that spends it
refuses deliveries for every WhatsApp trigger of the owner until the looping
trigger is paused. Meta retries the refused deliveries only within its retry
window. These four triggers' descriptions therefore say not to send a
WhatsApp message to a number that **Allowed Recipient Numbers** accepts. An
empty list accepts every number. Send alerts through another channel, or list
the customers' numbers and leave the operator's number out. A send does not
report a deleted status, so the deleted trigger carries no such note. The
runtime does not stop these loops yet.

The combined trigger stays in the palette. It is the only way to handle
messages and statuses in one flow. Its description no longer says that it
owns the callback override.

## Deleted statuses

Meta's Cloud API status webhook reference lists no deleted status. When a
customer deletes a message, the Cloud API sends a `messages` item of type
`unsupported` with error code 131051 instead. `_item` in
`services/triggers/providers/whatsapp/events.py` skips every message type
except `text`, so no trigger receives that item. The deleted trigger may
therefore never run against the Cloud API. The parser still accepts a deleted
status if Meta reports one. No live deleted payload was tested.

## Capabilities and policy

The capability catalog adds `whatsapp.trigger.message.<event>.webhook` for each
event, with the component class as its `component_ref`. Every one of them
uses the combined trigger's policy key,
`integrations.whatsapp.trigger.event.webhook`, so an administrator block on
WhatsApp triggers covers the new triggers too. The contract mirror in
`design/provider-integrations/contracts/whatsapp.v1.json` repeats the catalog
and records the shared receiver, the overlap of combined and received
triggers, and the missing deleted status as transport limitations.

## Installed bundle versions

The event triggers ship in `lfx-whatsapp` 0.2.0. The full `langflow`
distribution requires `lfx-whatsapp>=0.2.0`.

The provider descriptor lives in `langflow-base`, and discovery drops the
whole provider when a declared kind's component is missing from the loaded
bundle. `installed_kinds` in `provider.py` therefore declares an event kind
only when the installed bundle ships its class. A server that still has
`lfx-whatsapp` 0.1 keeps the combined trigger and its saved flows working,
and offers no event triggers.

## Events list

The Events list names a deleted status **Status deleted**, next to the
existing labels for the other statuses. The label is translated in all nine
catalogs.

## User guide

The published guide,
[WhatsApp Business components](../docs/Components/bundles-whatsapp.mdx),
lists the triggers and their outputs under **Choose a trigger**. That
section also warns about the two cases in
[Several flows for one delivery](#several-flows-for-one-delivery): a combined
trigger and a received trigger that both reply, and status triggers that start
their own flow again, and it notes that Meta's Cloud API does not currently
report deleted statuses. The guide's **Share the receiver** section explains
joining, handoff, and cleanup for flow builders.

## Tests

- `src/bundles/whatsapp/tests/test_event_triggers.py` covers each trigger's
  kind, settings, labels, and outputs, manual runs, outputs and node status
  for another event type, the send-loop note in the status triggers'
  descriptions, a reply to a received message, the capability catalog, and
  the unchanged combined trigger.
- `tests/unit/services/triggers/providers/whatsapp/test_kinds.py` covers the
  declared kinds, discovery against a bundle without the event triggers, and
  `normalize_config` for every kind.
- `test_runtime.py` in the same folder saves a combined, a received, and a
  failed trigger in three flows through the real reconciler. It checks one
  signed batch, each trigger's own ledger rows, retry dedupe, one flow run per
  trigger, and delivery to the others after the received trigger is paused.
  It then deletes the combined trigger's flow, which hands the receiver to
  the failed trigger, and the failed trigger's flow, which queues one
  cleanup.
  The policy test there blocks a failed trigger with the combined trigger's
  policy key.
- `src/frontend/tests/core/features/sidebar-whatsapp-triggers.spec.ts` checks
  that the palette marks the seven WhatsApp triggers and none of the three
  actions as triggers.
