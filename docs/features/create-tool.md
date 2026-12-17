# Create Tool (backend)

## Behavior

Create Tool turns one component into a named, reusable tool that belongs to a project. The user fixes some of the component's fields and lets the model fill the others. Every flow in the project can attach the tool to an Agent's Tool Catalog.

Tool Mode and wave A catalog rows (`kind` missing or `"component"`) are unchanged. See [agent-tool-catalog.md](./agent-tool-catalog.md).

## Storage

A created tool is a `Flow` row. There is no migration.

| Column | Value |
|---|---|
| `is_component` | `true` |
| `tags` | `["created_tool"]` |
| `folder_id` | the project |
| `user_id` | the creator |
| `action_name` | the name the model sees |
| `action_description` | the description the model sees |
| `name` | `action_name`, with a ` (n)` suffix when the user already has a flow by that name |

`data` holds the component node and the definition:

```
data = {
  nodes: [<the component node: code + template>],
  edges: [],
  created_tool: { version: 1, component_type: "<type>", fields: { <field>: "fixed" | "model" } }
}
```

A fixed field's value is stored only in the node template (`template[field].value`). The template's `load_from_db` decides how the value is read: `true` means it names a global variable, `false` means it is used literally. Secret inputs default to `load_from_db: true`, so a fixed literal key needs `load_from_db: false` in the node the client sends, or the run fails with `couldn't load the global variable`. The API shows it as `{"fixed": <value>}`. Keeping one copy means every existing secret scrubber already sees every stored value.

Created tools are kept out of every `GET /api/v1/flows/` listing, `GET /api/v1/projects/{id}` (paginated or not), the same-folder flow pickers (`helpers/flow.py`), and the set of flows an atomic project replacement compares against, so a replacement never deletes them. Exports, project download, and project deletion still see them.

## API

`src/backend/base/langflow/api/v1/created_tools.py`. Every route loads the project the way `read_project` does and calls `ensure_project_permission`: `READ` to list, `WRITE` to create, edit, or delete. An unknown project, another user's project, or a tool outside the project returns 404.

```
GET    /api/v1/projects/{project_id}/tools            -> 200 [CreatedToolSummary]
GET    /api/v1/projects/{project_id}/tools/{tool_id}  -> 200 CreatedTool
POST   /api/v1/projects/{project_id}/tools            {name, description, node, fields} -> 201 CreatedTool
PATCH  /api/v1/projects/{project_id}/tools/{tool_id}  any of {name, description, node, fields} -> 200 CreatedTool
DELETE /api/v1/projects/{project_id}/tools/{tool_id}  -> 204

CreatedToolSummary = {id, project_id, name, description, component_type, icon, fields, updated_at}
CreatedTool        = CreatedToolSummary + {node}
fields             = { <field>: {"fixed": <value>} | "model" }
```

- `name` must match `^[a-zA-Z0-9_-]{1,64}$`, the tool-name rule providers enforce, so an unusable name fails at save time with 422 rather than at run time. A second tool with the same name in a project returns 409.
- Every write (create, edit, import) passes the stored definition through `persist_and_strip_mcp_secrets`, as flow writes do. MCP credentials move to the user's encrypted `mcp_server` rows and global variables, and the node keeps variable references. At run time the MCP component resolves those references for the run's user, as it does on a canvas node.
- `fields` may only name inputs in the node's template. `code` can't be a field. Bad input returns 422 in FastAPI's validation-error form, with `loc` naming the field (`["body", "name"]`, `["body", "fields", "<field>"]`).
- Two saves of the same name at once: the one that loses gets the same 409, not a database error.
- The generic flow routes refuse to create or change a created tool with 400: `POST`/`PUT`/`PATCH /api/v1/flows/...`, batch create, flow or project upload, project replacement, and `flows_list`/`components_list` on `POST /api/v1/projects/`. A write is refused when the row is a created tool before it, or carries the `created_tool` tag after it. `DELETE /api/v1/flows/{id}` and project deletion still remove tools.
- A component blocked by the catalog policy returns 400, as a flow save does.

## The catalog row

```
{ kind: "created", tool_id: <uuid>, id, label, status, actions, searchable? }
```

`actions` work as on a wave A row: each action is matched by its tag, which is the component's own tool name. Only `status` and `approval_actions` are read. The action's `name` and `description` are ignored, because the definition names the tool.

## Building the tool at run time

Created rows are filled in when the Agent builds its tools, not before the graph is built. The flow payload never carries a definition.

The hook point is `AuthService.get_created_tool` (`src/backend/base/langflow/services/auth/service.py`), which calls `load_created_tool_for_run` (`src/backend/base/langflow/helpers/created_tools.py`). lfx calls it from `build_catalog_tools`. lfx itself never reads the database.

Standalone lfx (`lfx run`, `lfx serve`) stores no created tools. Its auth service inherits `BaseAuthService.get_created_tool`, which returns nothing, so every enabled created row fails the Agent build as unavailable. A third-party auth service that doesn't override the method behaves the same way.

The row is filled in at Agent build time for two reasons:

- There is no single place where every run builds its graph. `Graph.from_payload` is called from more than ten places: Playground build, v1 run, v2 workflow, HITL resume, Run Flow subflows, evaluations, deployments, warm graphs, and others. The Agent build is the one step every run path shares.
- Warm graphs are cached by the flow's `updated_at` (`services/warm_registry/service.py`). A definition copied into the payload would stay stale after the tool is edited, because editing a tool doesn't touch the flows that use it.

`load_created_tool_for_run` returns the definition only when all of these hold:

1. The run isn't public: the principal isn't `anonymous_public`, and lfx doesn't ask at all when `graph.source_flow_id` is set.
2. The tool is a created tool in the same project as the running flow. A tool that was deleted, or a flow that was moved to another project, makes the row unavailable. Moving the flow back restores it.
3. The run's user is active and passes `ensure_flow_permission(READ)` on the tool.

The tool's node then goes through `prepare_flow_build_for_user`, the check canvas builds use. It covers the catalog policy, the code-interpreter block, restricted mode (`allow_custom_components=false`), and admin-only mode (`custom_component_admin_only`, on by default, which blocks custom code for non-superusers). A refusal raises the existing `Flow build blocked: ...` message. lfx then passes the code through `resolve_trusted_code_for_build` before it runs, as `instantiate_class` does for a node.

When no definition comes back, the Agent build fails with:

```
Tool "<label>" isn't available in this project. Remove it from the Agent's tools.
```

lfx builds the component from the stored code, not from the registry type:

- Inputs marked `"model"` get Tool Mode. Every other input is fixed and takes the template's value. A fixed value with `load_from_db` resolves as a global variable, as a wave A setting does.
- The tool's argument schema holds only the `"model"` fields, even when there are none. Tool Mode would otherwise expose every input.
- A component with one tool output is named `action_name`. With several outputs, each tool is named `<action_name>_<tool>`. When that exceeds the 64-character limit providers enforce, `action_name` is shortened first, and a `_2`, `_3` suffix keeps the names unique.

## Checking each call

`ComponentStructuredTool._to_args_and_kwargs` refuses a model argument for a fixed field before the component runs:

```
<field> is fixed for this tool and can't be set.
```

Pydantic would otherwise drop the extra key silently.

Every call then runs `validate_tool_call` with `catalog_row_id` and `created_tool_digest`. The digest is a SHA-256 of the tool's name, field modes, and fixed template values, taken when the run started. The created branch refuses the call when:

- the row on the saved Agent is no longer `kind: "created"`, or a digest comes for a row that isn't created;
- the tool was deleted, or the flow left the tool's project;
- the saved digest differs: the name, a field's mode, or a fixed value changed.

A description-only edit doesn't refuse in-flight calls. Approvals are checked on the row's actions, as for wave A rows. A refused call reports `Tool settings changed or are unavailable. Start a new run before calling this tool.`

## Export and import

- `POST /api/v1/flows/download/` (one flow or a ZIP) and `GET /api/v1/projects/download/{id}` add a top-level `created_tools` array to each flow that uses created tools. Each copy is `{id, name, description, node, fields}`, scrubbed by `strip_flow_secrets` with the same variable-name rules as the flow.
- The project download no longer writes the created tool rows as files of their own. They travel inside the flows that use them.
- `POST /api/v1/flows/upload/` and `POST /api/v1/projects/upload/` read `created_tools`. For each copy, a tool already in the destination project with the same id, or else the same name, is reused unchanged. Otherwise the copy is created there with its scrubbed (empty) secrets. The flow's rows are then pointed at the tool ids in the destination project.

The editor's single-flow export builds its JSON in the browser, so it doesn't add `created_tools`. The frontend should call `POST /api/v1/flows/download/` for flows that use created tools.

## Deployments

A deployment carries a copy of each created tool its flows use, and that copy doesn't change until the next deploy.

- `GET /api/v1/projects/{id}/deployment-snapshot` doesn't list created tool rows as flows. Each flow that has a switched-on created row gets `data.created_tools`, with the same `{id, name, description, node, fields}` copies as an export. The copies go through the snapshot's strict secret scrub, and their variables, connections, models, and MCP requirements are added to the flow's.
- A switched-on row whose tool is no longer in the project fails the snapshot with 422 (`X-Langflow-Error-Code: snapshot_created_tool_missing`). The message names the flow and the row's label: `Flow "<flow>" uses the tool "<label>", which no longer exists in this project. ...` A switched-off row is skipped. An Agent whose API key is bound to a variable but left empty deploys: an empty bound value is kept as `""`. Only tools used by a switched-on row are scrubbed and embedded, so an unused or switched-off tool never blocks a deploy. A used tool holding a value the scrub can't carry, such as a literal secret, fails with 422 (`X-Langflow-Error-Code: snapshot_created_tool_unsafe`) naming the flow and the tool. A project with only created tools has nothing to deploy and returns `snapshot_empty`.
- The control plane copies each flow's `data` into the serving project's replacement operation unchanged. `PUT /api/v1/projects/{id}/replacement-operations/{op}` saves the copies as that project's created tools before it writes the flows. A tool with the same name is replaced, the flows' rows are pointed at the serving tool ids, and `data.created_tools` is dropped from the stored flow. A copy that no deployed flow uses any more stays in the serving project, as any replacement leaves a project's tools; no flow points at it.
- At run time the serving Agent loads the tool from its own project exactly as the editor does, so the code checks, fixed-field refusal, and per-call digest check are unchanged.
- Editing or deleting the tool in the editor doesn't change a running deployment. Deploy again to pick up the change.
- As on any flow, a literal secret can't be captured by a deploy. Bind a fixed secret to a global variable (`load_from_db: true`) before deploying.
- `build_project_artifact` (the zip package, exported for plugins; no OSS route calls it) still packages created tool rows as flows. Only the JSON deployment snapshot embeds them.

## Known limits

- An unused created tool isn't in a project export.
- Import never updates an existing tool, so a changed definition in the file is ignored when the project already has a tool by that name.
- A `"model"` field on an input type without Tool Mode, such as a secret, isn't offered to the model.
- Public runs never get created tools, including tools built from registry components, because their fixed values are the owner's settings. On a public run (`graph.source_flow_id` set) lfx skips each switched-on created row without asking the host, logs the row id at debug level, and the Agent runs with its other tools. Other runs still fail with `Tool "<label>" isn't available in this project…` when the tool is in another project, not readable, or deleted.

## Tests

- `src/backend/tests/unit/api/v1/test_created_tools.py`
- `src/lfx/tests/unit/components/models_and_agents/agent_helpers/test_created_tools.py`
