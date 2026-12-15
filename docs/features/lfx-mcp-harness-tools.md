# Build an agent harness through lfx MCP

The lfx MCP server (`lfx-mcp`) can create and configure typed projects, so a coding agent can build an Agent Harness without calling the REST API itself. The tools live in `src/lfx/src/lfx/mcp/project_tools.py`. They call the project routes with the caller's credentials, so the API authorizes every call.

## Project tools

| Tool | Route | What it returns |
|---|---|---|
| `list_project_types` | `GET /projects/types` | Every type, including plugin types, with its form (`template`) and starters. A field that runs a flow carries a `flow_contract`. |
| `create_project` | `POST /projects/` | The new project's id, name, description, and type. |
| `create_project_from_starter` | `POST /projects/starters/{starter}` | The new project. The starter's flows are in it. |
| `get_project` | `GET /projects/{id}` | The type, the saved `project_config`, and each flow's id, name, and description. |
| `update_project_config` | `PATCH /projects/{id}` | The save summary: `flows_updated`, `fields_skipped`, `flows_locked`, and `restore_version_ids`. |

## Slot tools

A harness field such as `hooks` or `tool_policy` runs a flow. Its `flow_contract` in `list_project_types` names the slot, the terminal output type, and a `validation_hint`.

| Tool | Route | What it does |
|---|---|---|
| `create_slot_flow` | `POST /projects/{id}/flow-baseline`, then `POST /flows/` | Creates the field's working baseline flow in the project, the same flow the UI's create button makes. |
| `check_slot_flow` | `GET /flows/{id}`, then `POST /projects/{id}/flow-outputs/validate` | Checks a saved flow against the field's contract without running it. Returns `valid`, `outputs`, and `reason`. |
| `list_binding_candidates` | `GET /projects/{id}/flow-outputs` | Lists the outputs that can fill the field, each with its flow's current `revision`. |
| `bind_slots` | `GET /projects/{id}/flow-outputs` once per field, then one config write | Binds one candidate output per item and saves once. An item names `field_name` and `flow_id`, and optionally `output_name`, `node_id`, and `options`. When several outputs match an item, it asks for `output_name` or `node_id` and lists each choice's `node_id`. When none does, it points to `check_slot_flow`. |

The recipe is `create_slot_flow`, then `update_flow_from_spec` to customize the flow, then `check_slot_flow`, then `bind_slots`. The recipe never builds a slot flow on its own, because most slot flows only run inside a harness.

### Binding composition

`bind_flow_output` composes a binding. It lives in `lfx/projects/flow_slots.py`, outside MCP. It reads the binding model and the cardinality from the field's slot definition in `HARNESS_BINDING_SLOTS`, so it names no slot. It keeps only the model's fields from the candidate row, adds the binding settings from `options`, and validates the result with `ProjectFlowBindings` before anything is saved.

An output is its `flow_id`, `node_id`, and `output_name`. The two calls differ:

- Without `options`, every binding of the output takes the candidate's revision and keeps its own settings, such as a hook's `on_event` or a context timeout. This is how an agent accepts an edited flow, even a hook bound on two events. An output with no binding gets one with the default settings.
- With `options`, the binding takes those settings. A binding model can name `identity_fields`, the settings that make two bindings of one output distinct. A hook names `on_event`, so a hook is one output on one event. The binding with the same output and the same identity values is replaced, and the list field `hooks` appends any other. A single field replaces its binding.

`update_flow_from_spec` rebuilds every node with a new id, so after that edit no binding has the exact output. The caller passes `live_outputs`, the output of every current candidate. A binding matches when it has the candidate's output, or when it has the same `flow_id` and `output_name` and its own output is no longer live. With `options`, a match also needs the same identity values. A rebind then follows a flow whose bound node was replaced, which the UI can also do, and a second live component that shares the output name keeps its own binding. An empty `options` object counts as no options, because some MCP clients send `{}` for an unset object.

One limit remains. When one flow has two bound components that share an output name and a spec edit replaces both, neither old output is live. A rebind of either new node then matches both bindings and moves them onto the node picked.

Binding again with the same `options` changes nothing. An appended hook gets the next `priority`, as the harness page does: the larger of 0 and the highest priority, plus 1, at most 10000. It runs after the others. A replaced hook keeps its `priority` unless `options` sets one.

A binding that fails validation is refused before anything is saved. The error names each cause the way a harness save does, such as `flow_bindings.hooks.0.on_event: Field required`, and lists the settings that `options` takes.

### Review

Binding a flow's current revision counts as reviewing it. The tool descriptions say so. An agent acts with the user's credentials, and binding the current revision is the same write as **Use this revision** in the UI. When a bound flow changes, the server refuses every save of the project until the flow is bound again.

Every save checks every binding, so a save that binds one flow is refused while another bound flow is out of date. The harness page avoids this by saving the whole form once. `bind_slots` does the same for MCP: it composes each binding in turn and saves once. Bind a new output, or rebind every bound flow you changed, in one `bind_slots` call.

The items are typed, so MCP clients see their fields, and the schema forbids any other key. A setting written next to `field_name` instead of inside `options` is refused rather than dropped. `batch` passes items as plain dicts without that check, so `bind_slots` also checks the keys and names the expected ones when a key is missing or unknown.

### Hand-written binding inputs are refused

The Agent component holds each binding in a hidden input, such as `context_binding` or `hook_bindings`. Only a harness save may write those inputs: the save checks the binding, pins the flow's version, and records which project wrote it. A value written any other way skips that review, and the next harness save for that Agent fails with "independent canvas edits".

`reject_harness_binding_inputs` in `lfx/graph/flow_builder/component.py` refuses these inputs. The set comes from `harness_binding_inputs` in `lfx/projects/flow_slots.py`, which reads every registered project type, plugin types included. A field's slot names its input as `agent_input_name`, and the harness save writes that input when the slot has an `origin_key`, the same test that `runtime_binding_fields` uses. `runtime_binding_fields` reads builtin slots only, so it would miss plugin types. Instructions have no `origin_key`, so `system_prompt` stays ordinary Agent text. The set adds `skill_bindings`. `api_editable` cannot be the filter, because `model` and `system_prompt` are also not API-editable.

Three paths call the guard: `configure_component`, which serves MCP's `configure_component` and the Assistant's live edits, and the two Assistant paths that skip it, the review-mode proposal in `ConfigureComponent` and `ProposeFieldEdit`. Those two share `_check_configure_params` in `mutate_tools.py`, which also runs the model provider gate and the SmartRouter mode check. The error names `bind_slots` for MCP callers and the harness's project config for the Langflow UI.

## Pack, report, and candidate tools

| Tool | Route | What it does |
|---|---|---|
| `get_tool_pack` | `GET /projects/{id}/tool-pack` | Returns the manifest. Its `reference` goes in a harness's `tool_packs` or a skill's `tool_packs`. |
| `get_skill_pack` | `GET /projects/{id}/skill-pack` | Returns the manifest. Its `reference` goes in a harness's `skill_packs`. |
| `list_reports` | `GET /projects/{id}/reports` | Returns a page of report summaries. Pass `next_cursor` as `cursor` for the next page. |
| `get_report` | `GET /projects/{id}/reports/{flow_id}/{report_id}` | Returns one report with its sources. |
| `export_harness_candidate` | `GET /projects/{id}/harness-artifact` | Writes the `.lfpkg` candidate to a new local file and returns its path, size, and digest. |

`export_harness_candidate` opens the file in exclusive-create mode, so it never replaces a file that exists. The stdio server runs on the user's machine, so the path is local to the user. The HTTP mount at `/api/v1/agentic/mcp` runs inside the Langflow server, where a caller-chosen path would be on the server's file system, so the mount excludes this tool the same way it excludes `login`.

The exclusion list is not enough on its own. The mount checks each action of a `batch` call only when `actions` arrives as a list. When `actions` arrives as a JSON string, FastMCP parses it after that check, so the tool would still run. For that reason, the tool also refuses whenever it runs inside a host mount, which `client_scope` marks with the request scope. The same gap reaches `login`, which predates this work and gets its own fix.

Serving stays in the CLI: `lfx serve <path>`. A candidate needs durable approval when its `tool_policy` is `ask` or when it binds a Permissions flow, because that flow can answer "ask". `lfx serve` cannot provision durable approval, so it refuses that candidate.

The client method `LangflowClient.get_file` returns the response of a file download, because the other client methods parse JSON. It uses the same send method, so a refusal keeps the server's `detail`.

## How a config write works

`PATCH /projects/{id}` replaces `project_config` as a whole. A client that sends part of a config unbinds every field it leaves out. For that reason, every MCP config write goes through one function, `_write_project_config`. It reads the saved config, applies a change, and saves the whole config.

`update_project_config` takes top-level keys. Each key replaces the saved value, and a `null` value removes the key. Keys that the call does not name stay as they are.

`update_project_config` and `bind_slots` send the config they read as `expected_project_config`, or `null` when the project has no saved config. If the saved config changes before the write, a server that checks this field returns `409` without applying the edit. Servers that ignore the field can still overwrite concurrent changes.

Neither tool retries automatically. Use `get_project` to see what changed before you retry. A retry reads the latest config and reapplies your edit, which can replace a concurrent change to the same key or binding.

## Errors

When the API refuses a call, the error keeps the server's `detail`. `LangflowClient` adds it to the error of its `get`, `post`, `patch`, and `delete` requests, so the tools that use them show the server's reason. Its streaming request and `login` do not, so `run_flow`, `validate_flow`, and `run_assistant` still fail without the detail. For example, a harness save with an invalid hook binding fails with `PATCH /projects/<id> failed (422): Invalid flow bindings. ... flow_bindings.hooks.0: Controlling hooks must stop on failure and cannot run after a model call.` The refusal names the location and the message of each validation error, and never the submitted value.
