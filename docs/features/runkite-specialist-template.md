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

Starter refresh previously removed MCP inputs discovered from a remote tool
because they do not exist in the static core component template. It also
replaced the discovered tool options with an empty dropdown. The template's
connected message input and saved run identity then disappeared during normal
startup. Refresh now preserves those MCP arguments and discovered options while
still updating core fields, embedded source, metadata and field order. Outputs
follow the existing refresh rules: this template's normal Table output is
refreshed, while Tool Mode and existing Tool outputs keep their configuration.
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

Requalification on December 17, 2026 used the locked Langflow/LFX 1.15.0
candidate at `4f92844fa344e02b46d95b1d6f3f9212826ea994`, with Runkite source
`7ab44f24f24e64f15c13a3de45f246a03d314547`. The MCP Tools and Parser snapshots
were refreshed from that candidate; all four component sources match its
built-in code.

Native cookie-session authentication, JSON import, saved-flow reload,
Credential-global resolution and remote execution passed. The two intentional
operations produced two managed runs and two worker assignments. Retained
replay, conflicting input, terminal errors and credential replacement preserved
the boundaries described below. The local fixture used the documented
`127.0.0.1` host allowlist; SSRF protection remained enabled.

The focused backend and starter checks passed: 60 tests, with four schema
checks skipped for other starters without input components. The applicable
pre-commit checks passed. This candidate qualification used backend APIs;
the browser captures below remain from the original 1.14.0 qualification.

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
