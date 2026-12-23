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

The builder sidebar and the connection field on the canvas read this list in
follow-up changes. They share one flow-scoped `/api/v1/integrations` query so
the per-user metadata read limit (60 a minute by default) isn't spent per node.
