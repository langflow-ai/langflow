# Integration availability for builders

Builders need to see which integrations they can use before they create a
connection. Two states look the same today: an integration that needs a
connection, and an integration that an administrator turned off. This note
records how the API tells them apart and what it never discloses.

## What the palette already does

`GET /api/v1/all` filters integration components by policy only. A component is
removed when its provider is outside the effective ceiling or when every action
it declares is blocked. The filter never reads the caller's connections, so a
builder with no connection for an approved provider still sees every component
that needs one. A test in
`src/backend/tests/unit/services/test_integration_policy_discovery.py` locks this
in.

A component that needs a connection can be placed on the canvas. Its connection
field offers **Add connection**, which opens the connection dialog over the
canvas. Settings > Connections still works.

## Restricted providers on `GET /api/v1/integrations`

The response has a `restricted_providers` list next to `providers`:

```json
{
  "providers": [],
  "restricted_providers": [
    {
      "provider_id": "jira",
      "display_name": "Jira Cloud",
      "icon": "Jira",
      "reason": "organization_policy"
    }
  ],
  "deployment_context": "self_managed"
}
```

A loaded provider is restricted when either of these is true for the caller:

- The provider is outside the effective ceiling.
- The provider is approved, but every action it declares is blocked.

This is the same decision that removes the provider's components from
`GET /api/v1/all`, so the list explains what the palette hides.

### Who sees it

Every authenticated caller receives the list, not only superusers. The list
follows the same inputs as `providers`:

- The `provider` query parameter narrows it to one provider.
- The `flow_id` or `project_id` scope reaches the policy service, so a plugin
  ceiling scoped to a workspace or project gives the same answer here as on
  `/api/v1/all` for that flow.

A superuser who sends `include_blocked=true` still receives blocked providers in
`providers` with their decisions attached. The restricted list is also present
in that response.

### What it never discloses

Each entry carries only the provider ID, the manifest display name, the
manifest icon, and a reason. It never carries:

- Capability IDs or action names.
- Policy keys, blocked or allowed.
- The configured ceiling, including providers in the ceiling that aren't
  loaded.

A provider with at least one allowed action isn't listed. Action-level blocks
stay hidden from builders, as before. `GET /api/v1/integrations/policy/effective`
is unchanged: it still trims `loaded_provider_ids` to the allowed set for
non-superusers.

### One reason for every policy source

The policy snapshot already includes plugin narrowing. A deny from the policy
bundle, a plugin ceiling, or a license check in an extension all appear with the
same `organization_policy` reason. OSS can't tell these sources apart, so the
copy a client shows must be generic. A plugin-supplied reason can be added
later as another `reason` value.

## Compatibility

The field is additive. A client that ignores it behaves as before. No route was
added, so the authorization endpoint matrix doesn't change, and no migration is
needed. `src/backend/tests/unit/api/v1/test_integration_schema_stability.py`
pins the new field names and the reason vocabulary.

## Enforcement doesn't change

The list only reports decisions the server already made. These checks stay
authoritative:

- The integration and trigger filters on `GET /api/v1/all`.
- Flow save and template filtering.
- The policy checks on OAuth registration and start, and on connection create.
- The component execution gate.

A client that ignores the list, or a builder who bypasses the UI, still gets the
existing `403` or build failure.

## Clients

### One shared read

The builder sidebar reads `/api/v1/integrations` once per open flow. The
`useIntegrationAvailability` hook in
`src/frontend/src/controllers/API/queries/connections/` sends the flow's
`flow_id`, so a ceiling scoped to a workspace or project gives the same answer
as the palette. The hook returns two things:

- `available`: a map of approved providers, keyed by provider ID, with each
  provider's display name, icon, and the caller's connection count.
- `restricted`: the `restricted_providers` list as the server sent it.

The query key includes the scope, so two flows never share an answer. Every
caller in the same flow shares one cache entry. The entry stays fresh for 30
seconds and isn't refetched on window focus, so the per-user metadata read
limit (60 a minute by default) isn't spent per row or per node. Creating or
deleting a connection invalidates every `connections` query, this one included.

The sidebar skips the read when the `ENABLE_INTEGRATIONS` flag is off or no
flow is open. An older server that omits `restricted_providers` reads as an
empty list.

### Needs a connection

A sidebar row for a component that needs a connection shows a **Plug** icon.
The row's tooltip and its accessible description say:

> Needs a Slack connection. Add one from the component after you place it.

The hint appears only when all of these are true:

- The component has a `connection_ref` field that names a provider, and either
  the field is required or the component is a trigger.
- The provider is in `available`.
- The caller has no connection for that provider.

Provider triggers, such as Slack: On Message, declare their `connection_ref`
field as optional so the downstream flow can run by hand. A trigger still can't
be armed without a connection, so the sidebar counts the field on any component
that carries `metadata.trigger_kind`. An optional field on any other component
doesn't count, because pasted credentials can satisfy it. Core triggers, such
as Inbound Webhook and Schedule, have no `connection_ref` field and get no
hint.

An unknown provider, or a catalog that hasn't answered yet, gets no hint. The
client doesn't guess.

The hint never disables the row. The builder can still drag, click, or press
Enter to add the component, then add a connection from its field.

### Precedence on a row

A row shows one reason. The first that applies wins:

1. A catalog policy block.
2. A placement constraint, such as a second Chat Input. This includes a pending
   or denied write permission.
3. The connection hint.

A trigger component keeps its lightning icon as its only trigger marker. The
**Plug** icon, when shown, follows it.

### Turned off by your organization

The Bundles section ends with a group named **Turned off by your
organization**. It lists each entry in `restricted`, with the provider's icon,
display name, and a lock. Each entry's tooltip and accessible description say:

> Your organization has turned off Jira Cloud. Contact your administrator.

An entry can be focused but can't be dragged or added. The group shows the
provider level only, as the API does. It never names actions or the ceiling.

Search matches an entry by display name or provider ID, ignoring case and
spaces. A search that matches only turned-off providers shows the group instead
of the "No components found" message, and opens it. A port or component filter
hides the group, because turned-off providers have no handles to match.

These decisions live in the pure helpers in
`flowSidebarComponent/helpers/get-restricted-integrations-view.ts`. Unit tests
cover the helpers, and
`flowSidebarComponent/__tests__/restricted-integrations-wiring.test.tsx`
renders the sidebar to check that it passes the group to Bundles, opens it on
search, and hides it under a port filter.

### Accessibility

The row tooltip hangs off the outer row, which isn't focusable. So the
focusable row and each turned-off entry carry `aria-describedby`, which points
to a visually hidden copy of the reason. A row that can't be added also carries
`aria-disabled="true"`. A row with no reason carries neither.

### Strings

The copy lives under `sidebar.integration.*` in all nine catalogs:

- `needsConnection`
- `restricted`
- `restrictedGroup`

The connection field on the canvas uses the same hook in a follow-up change.
