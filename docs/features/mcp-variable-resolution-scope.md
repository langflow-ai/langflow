# Which MCP server configs can read account variables

## Behavior

The MCP Tools component connects to a server whose config comes from one of two places.

- A server that the user saved through the server manager in **Settings > MCP Servers**.
- A config that the flow carries in the component's `mcp_server` value. An imported flow or a deployed flow can carry one. Saving such a flow can also store the config as a server row, and that row still counts as carried by the flow.

A config can name global variables, either as a whole value or as a `{{NAME}}` placeholder. Langflow resolves those names before it opens the connection. Which variables it resolves from depends on the account that runs the flow.

| Account | Server saved through the server manager | Config the flow carries |
| --- | --- | --- |
| Not governed by a deployment variable policy | Resolves from the account's stored variables, where the variable service can list them. Request overrides apply to headers. | Resolves nothing. A `{{NAME}}` placeholder fails with `MCP variables are unavailable (NAME)`. |
| Governed by a deployment variable policy | Resolves from the approved variables only. | Resolves from the approved variables only. |

The tool count in **Settings > MCP Servers** follows the same table.

## Why the two accounts differ

An imported flow can point its config at any host. If that config could read the account's variables, running the flow would send them to that host. An account with no deployment policy therefore resolves variables only for servers the user saved through the server manager.

A deployment variable policy answers a different question first. The extension that registers `register_runtime_variables_resolver` returns the full set of variables that an operator approved for the account. Langflow treats that set as the only source.

- A `{{NAME}}` placeholder outside the approved set fails the run before a connection opens.
- Request overrides are ignored.
- The account's other stored variables are never read.

A deployed flow must carry its config, because the account that runs it holds no saved server. That config holds variable names and no values, so the same flow connects to each environment's own server with each environment's own credentials.

## Tests

- `src/backend/tests/unit/components/models_and_agents/test_mcp_component.py`
  - `test_flow_server_does_not_receive_account_variables`
  - `test_bound_account_resolves_flow_server_from_approved_variables`
  - `test_bound_account_refuses_unapproved_flow_server_variable`
- `src/backend/tests/unit/api/v2/test_mcp_discovery.py`
  - `test_action_count_only_resolves_variables_for_managed_servers`
  - `test_action_count_resolves_flow_saved_server_for_bound_account`
