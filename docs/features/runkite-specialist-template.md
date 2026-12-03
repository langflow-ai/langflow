# Runkite Specialist template

## Caller and purpose

A Langflow author already has a specialist running on a self-hosted Runkite
control plane and wants to call it from a Langflow flow. The template uses the
existing MCP Tools client. It adds no component, runtime dependency, model
provider, or server process to Langflow.

The provider-free `echo_agent` is a first-call example. After verifying it,
the author can select another authorized specialist. The surrounding flow and
application authentication stay in Langflow. Only the selected remote
specialist executes as a Runkite-managed run.

## Flow and configuration

`Chat Input -> MCP Tools -> Parser -> Chat Output`

All four nodes use the built-in component snapshots from the target release
branch. The MCP response uses that branch's `Table` output, which Chat Output
already accepts. A Parser extracts its `text` column so Playground shows the
specialist's answer instead of a raw table. The flow uses the Runkite caller
credential and requires no model-provider key. The `{text}` pattern fits the echo specialist's plain
text result. A different specialist returning a JSON object needs a pattern
matching its actual columns, or the Parser's Stringify mode.

Starter refresh previously removed MCP inputs discovered from a remote tool
because they do not exist in the static core component template. It also
replaced the discovered tool options with an empty dropdown. The template's
connected message input and saved run identity then disappeared during normal
startup. Refresh now preserves those MCP arguments and discovered options while
still updating core fields, embedded source, metadata, outputs and field order.
The existing `MCP` sidebar alias receives the same preservation behavior.
This addresses current component snapshots; it does not add a migration for
arbitrary older component `_type` changes.

The shipped template references only the MCP server name
`runkite-specialist`. The user configures the actual URL and Authorization
header in Langflow Settings. The distributed JSON contains neither a configured
destination nor a credential. Native discovery can later copy server
configuration into a saved flow, so inspect subsequent exports before sharing
them. With this setup, the Authorization header remains a Credential-variable
reference. The setup Note explains the
`RUNKITE_AUTHORIZATION` Credential global variable and the least-privilege
`agents:echo_agent:run` caller grant available in Runkite v0.10.0.

TLS verification stays enabled. Private endpoints require the Langflow
operator's explicit `LANGFLOW_SSRF_ALLOWED_HOSTS` allowlist, rather than
disabling SSRF protection. The component timeout is 60 seconds and bounds
delivery only, not the remote worker lifetime.

## Why manual invocation

The template deliberately leaves Tool Mode off. The user selects a unique
Run Id for each new logical operation and reuses the exact agent, input,
Thread Id and Run Id for an uncertain retry. The retained Runkite run is the
deduplication boundary. A Thread Id alone does not deduplicate an operation.

The stock MCP Tools component does not persist an application operation
receipt before dispatch. A model choosing an ID cannot provide that
guarantee. Automatic agent/tool execution therefore needs an application-owned
wrapper that persists and enforces operation identity, outside this template.
Keeping that boundary explicit avoids presenting a manual smoke test as a
production retry mechanism for side effects.

## Failure and authority boundaries

- Runkite run failures remain MCP tool failures.
- A lost response, a closed Playground, or a component timeout does not prove
  that the remote operation failed, stopped, or rolled back.
- Connector approvals stay in Runkite Review/Admin. This flow has no approval
  or cancellation grant and does not implement approval resume.
- Changing the selected tool does not narrow an overprivileged server key.
  Change the caller grant together with the intended specialist.
- Runkite does not govern ordinary local Langflow tools just because the
  flow contains an MCP Tools node.

## Qualification

Local qualification on December 3, 2026 used the locked Langflow/LFX 1.14.0
candidate at `ea1180086118ebfc11c5ce26b1cfaeda7ee2f8da`, with the refresh fix
above and a production frontend build. The test uploaded the actual template
through Langflow's native JSON import endpoint, configured the server and a
Credential global variable through native APIs, and executed its MCP Tools,
Parser and Chat Output nodes against a real local Runkite plane and Python
LangGraph worker.

Two intentional operations produced two durable runs and two real worker
assignments. Reloading the saved flow and repeating its successful operation
replayed the retained answer. Conflicting input was rejected. A terminal
remote error remained an error on retry. Replacing the configured Credential
with an invalid value blocked invocation; restoring it recovered the retained
result without another assignment. No credential value was included in the saved
flow or qualification receipt.

The native browser Playground also displayed the real specialist's answer,
and the editor and Playground screenshots accompany the template submission.
All eight template-specific cases in the existing starter-project test suite
passed without adding a skip or weakening a gate. These generic build/event
checks are separate from the real remote-execution evidence above.

This qualification covers a provider-free, plain-text specialist through the
documented narrow caller profile on one local deployment. It does not qualify
live model providers, automatic tool execution, approval resume, or a
production proxy/multi-replica deployment. The older native LFX 1.13.2 headless
probe remains supporting protocol evidence only.

## Local qualification screenshots

Configured starter on the tested release candidate:

![Runkite Specialist flow in the native Langflow editor](../static/img/runkite-specialist-template.jpg)

Provider-free fixture reply in Playground:

![Native Playground displaying the real specialist reply](../static/img/runkite-specialist-playground.jpg)
