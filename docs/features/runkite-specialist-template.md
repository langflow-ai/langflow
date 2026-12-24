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
credential and requires no model-provider key. The `{text}` pattern fits the
echo specialist's plain-text result. Use ordinary prose for the first call.
MCP Tools parses a JSON-object reply such as `{"answer":42}` into a Table with
an `answer` column and no `text` column, so the current Parser pattern fails.
This also happens when the echo specialist repeats a JSON-object input.
Adjust the pattern to the returned columns or select Stringify before using
structured results.

This starter depends on the [MCP refresh fix](https://github.com/langflow-ai/langflow/pull/17303).
The static MCP component template lacks the fields and tool options discovered
from a server. Without the fix, startup can drop the connected message input,
the saved operation ID and the tool choices. With the fix, a regular refresh
preserves those values for both `MCPTools` and the `MCP` alias while updating
component source and metadata. Changes to the component's `_type` follow
the existing migration path.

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

Keep advanced Input unset for this message-based example. The native MCP Tools
component also omits an optional empty object (`{}`) instead of sending it.
A non-empty Input object overrides Message; an empty object does not. Explicit
empty-object input is therefore unsupported through this template, even though
Runkite's raw MCP API distinguishes a supplied empty object from an omitted one.

## Why manual invocation

The template deliberately leaves Tool Mode off. The user selects a unique
Run Id for each new logical operation and reuses the exact agent, input,
Thread Id and Run Id for an uncertain retry. The retained Runkite run is the
deduplication boundary. A Thread Id alone does not deduplicate an operation.
Before retrying, verify that the connection still reaches the original Runkite
durable store and tenant. If you cannot verify that, inspect and reconcile the
original run instead of resending. Equivalent replicas must share both.
Repointing the server URL or changing its credential to a different store or
tenant can dispatch a second run with the same Run Id. Reconcile the original
destination before changing that configuration after an uncertain outcome.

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

### Langflow 1.15.0 candidate

On December 25, 2026, the starter was tested together with the MCP refresh
fix (`2ed13ad`) on the locked Langflow/LFX candidate at `998672e`, using
Runkite `6dee664`. The Parser snapshot was refreshed from this candidate.
All four embedded component sources matched the built-in components.

The native API test imported the starter, configured a Credential and MCP
server, and ran the flow against a local Runkite worker. Two intentional
operations produced two managed runs and two worker assignments. Reloading
the flow and retrying the same operation returned the retained result without
another assignment. Conflicting input and invalid credentials were rejected.
A terminal error remained an error on retry. The loopback fixture used the
documented `127.0.0.1` allowlist with SSRF protection enabled.

With both changes applied, 60 focused tests passed. Four schema checks
skipped unrelated starters without an input component. This run covered the
backend API. The browser captures below are from the 1.14.0 qualification.

### Langflow 1.14.0 original qualification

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

Configured starter during the original Langflow 1.14.0 qualification:

![Runkite Specialist flow in the native Langflow editor](../static/img/runkite-specialist-template.jpg)

Provider-free fixture reply during the original Langflow 1.14.0 Playground qualification:

![Native Playground displaying the real specialist reply](../static/img/runkite-specialist-playground.jpg)
