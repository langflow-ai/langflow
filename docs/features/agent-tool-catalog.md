# Agent Tool Catalog

## Behavior

The Agent component has a **Tool Catalog** field. A user attaches a registry component to the Agent as a tool without adding a node to the canvas. Each attached component is a row with its own on/off switch, its settings, and its actions.

Catalog tools and wired tools work side by side. Tool Mode and the Agent's **Tools** handle are unchanged. Only `AgentComponent` has the field. The ALTK Agent copies the Agent's inputs but doesn't get it.

Attaching a component calls `POST /api/v1/custom_component/update` with `field: "tool_mode"`, the same call the Tool Mode toggle makes. There is no new endpoint.

## The `tool_catalog` field

`ToolCatalogInput` (`src/lfx/src/lfx/inputs/inputs.py`) saves a list of rows in the flow JSON. A flow saved before this field existed loads with an empty list.

```
CatalogRow = {
  id: string,                      // stable uuid, used by the permission check
  component_type: string,          // registry type as in /api/v1/all, never code
  display_name: string,
  label: string,                   // defaults to display_name
  icon: string,
  category: string,
  status: boolean,                 // whole-tool switch
  settings: { [inputName]: any },  // non-tool_mode inputs, plain values
  settings_load_from_db: string[], // settings whose value is a global variable name
  actions: ToolsMetadataRow[]      // same shape as template.tools_metadata.value
}
```

- Only settings named in `settings_load_from_db` resolve as global variables. Any other setting is used literally.
- A setting missing from `settings` takes the component's default value and its default `load_from_db`, as a freshly dropped node would.
- Settings keyed by a `tool_mode` input or by a name the component doesn't have are ignored.

## Building catalog tools

`build_catalog_tools` (`src/lfx/src/lfx/components/models_and_agents/agent_helpers/tool_catalog.py`) runs when the Agent builds its agent. For each row with `status: true` it does the following:

1. Checks the component type against the catalog policy and loads its class from the registry. A missing, blocked, or custom-code type fails the build with `Tool "X" isn't available here: it isn't installed or your admin has blocked it. Remove it from the Agent's tools.`
2. Applies the settings and resolves global variables. A `null` setting (nulled by a scrub) counts as not provided, as on a node: the component's default applies, except a default that names a global variable, which becomes empty instead of being resolved. A required setting left blank fails with `Tool "X" needs <field>. Open it in the Agent's Tools and fill it in.` A value its input rejects fails with `Tool "X" has an invalid <field>. Open it in the Agent's Tools and fix it.`
3. Turns the saved actions into a `tools_metadata` DataFrame. An action without a saved `status: true` is off. An action the component gained after the row was saved isn't in the row, so it is off too. Tool Mode turns new actions on; the catalog deliberately doesn't.
4. Tags each tool with the row id (`tool_catalog_row_id`) and the row label (`source_label`).

The Agent then merges wired tools and catalog tools and runs `disambiguate_tool_names` over the combined list. On a retried attempt the Agent drops the previous attempt's catalog tools and builds them again.

## Checking each call

Tools are built from the flow as saved when the run starts. The user can change a row during the run, so every call checks the saved flow again before it executes.

A catalog tool sends `validate_tool_call` (`src/backend/base/langflow/services/auth/service.py`) the Agent's node id as `component_id` and the row id as `catalog_row_id`. The catalog branch:

- Finds the Agent node, then exactly one `tool_catalog` row with that id. The call is refused if the row is gone or its `status` isn't `true`.
- Finds the action by tag and refuses it unless its `status` is `true`. A catalog action with no `status` counts as off. A wired row with no `status` still counts as on.
- Applies the same name and approval checks as the Tool Mode branch.

A refused call reports `Tool settings changed or are unavailable. Start a new run before calling this tool.` Turning a row or action off stops the next call in a run already in progress. Turning one on reaches only the next run.

Auth services that don't accept `catalog_row_id` keep working for wired tools, because only catalog calls pass the argument.

## Public and shared runs

Rows get exactly what node fields get on every run that executes a secret-scrubbed graph (`src/backend/base/langflow/utils/flow_secrets.py`):

- Public runs (v1 `build_public_tmp`, a signed-in non-owner building a public flow, the v2 public stream, A2A, public MCP) never use the owner's credentials. The scrub nulls a row's password settings and listed variable names, and adds a null for a secret setting left at its default (a node shows that default as its value, so the scrub nulls it there too). The tool then fails with `Tool "X" needs <field>`, as a node runs with an empty key.
- A shared editor's run with an unsaved canvas gets the owner's values back from the stored graph, matched by row `id`. A null the scrub added is dropped again on save and run.
- Request variables (`X-LANGFLOW-GLOBAL-VAR-*`, public MCP) restore only a name the stored row lists in `settings_load_from_db`, or an untouched default with `load_from_db`, and only when the request supplies it. While resolving settings the row borrows the Agent's node, so a request variable wins over the database as it does for a node field.

## Component checks

A row builds a registry component without a node, so the node checks in `src/lfx/src/lfx/utils/flow_validation.py` see each row as the node it builds (`_tool_catalog_node_views`). The view has the row's `component_type`, the server's code for that type (looked up the same way the catalog build loads it, so aliases and `ext:` keys resolve to the code that runs), the registry template with the row's settings as values, and Tool Mode on. Rows in group nodes and rows in an Agent row's own `tool_catalog` setting are included. Switched-off rows are checked too.

- Public runs (`validate_public_flow_no_code_execution`, used by v1 `build_public_tmp`, the v2 public stream, A2A, and public MCP) refuse a row of a code-execution or flow-invoking type, an MCP Tools row with a stdio server, and any API Request row (the model supplies the URL in Tool Mode). A row whose type this server doesn't have, or a malformed row, is refused too.
- The interpreter gate (`check_code_execution_components_and_raise`, used when `block_code_interpreter_components` is on and for non-admins under `custom_component_admin_only`) refuses a code-execution row at build time. Unknown types are left to the Agent build, which names the unavailable tool.
- Custom-code and catalog-policy checks don't need a view: a row runs only the registry's code, and the Agent build calls `validate_catalog_policy_for_component_type` for each row.

## Duplicate tool names

When two tools on one Agent share a name, `disambiguate_tool_names` (`src/lfx/src/lfx/base/tools/component_tool.py`) renames each one with its copy's label: the catalog row's `label`, or the wired node's display name. The label is also added to the description as `(from <label>)`. Copies whose labels also clash, or that have no label, keep the node-id suffix. Names that don't clash are unchanged.

The permission check compares against the name captured before the rename, so renamed tools still pass.

## Approval and HITL detection

`template_requests_approval` (`src/lfx/src/lfx/run/hitl.py`) treats a node as approval-gated when a wired `tools_metadata` row or any `tool_catalog` action has a non-empty `approval_actions`. It ignores row and action status, so a switched-off tool still counts. The v1 run guard (`src/backend/base/langflow/api/v1/run_validation.py`) and `flow_has_blocking_pausing_node` both use it.

## Tweak protection

A run tweak can't change a `tool_catalog` field, because a tweaked row would let an API caller attach any registry component to the Agent. `PROTECTED_TWEAK_FIELD_TYPES` in `src/lfx/src/lfx/utils/flow_validation.py` lists the refused field types, `code` and `tool_catalog`.

The frontend mirrors these rules in `src/frontend/src/modals/apiModal/utils/api-exposure-rules.ts` so the UI doesn't offer an API toggle the backend refuses. `test_frontend_mirrors_tweak_refusal_rules` fails when the two sides disagree, including on field types.

## Known limits

- A catalog component has no graph vertex. Components that read the flow id or other vertex data, such as `flow_id`-dependent components, don't work as catalog tools.
- Table and dict settings aren't resolved as global variables. Only string settings listed in `settings_load_from_db`, or untouched string defaults with `load_from_db`, resolve.
- A malformed row, one that isn't a dict or lacks `id` or `component_type`, fails the whole Agent build rather than skipping that row.
- Settings with a `refresh_button` keep the options from the component palette. The catalog doesn't run the component's build-config refresh, so options that depend on other settings aren't loaded.

## Tests

- `src/lfx/tests/unit/components/models_and_agents/agent_helpers/test_tool_catalog.py`
- `src/lfx/tests/unit/base/tools/test_duplicate_tool_names.py`
- `src/lfx/tests/unit/run/test_hitl_approval_detection.py`
- `src/lfx/tests/unit/test_tweaks_policy.py`
- `src/lfx/tests/unit/utils/test_flow_validation.py::test_frontend_mirrors_tweak_refusal_rules`
- `src/backend/tests/unit/services/auth/test_tool_policy_lifecycle.py`
- `src/backend/tests/unit/api/v1/test_run_hitl_block.py`
- `src/backend/tests/unit/components/models_and_agents/test_tool_catalog_global_variables.py`
- `src/backend/tests/unit/utils/test_flow_secrets_tool_catalog.py`
- `src/lfx/tests/unit/utils/test_public_tool_catalog_rows.py`
- `src/backend/tests/unit/api/test_tool_catalog_public_refusal.py`
- `src/backend/tests/unit/api/test_tool_catalog_scrubbed_runs.py`
