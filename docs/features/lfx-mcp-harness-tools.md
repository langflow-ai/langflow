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

## How a config write works

`PATCH /projects/{id}` replaces `project_config` as a whole. A client that sends part of a config unbinds every field it leaves out. For that reason, every MCP config write goes through one function, `_write_project_config`. It reads the saved config, applies a change, and saves the whole config.

`update_project_config` takes top-level keys. Each key replaces the saved value, and a `null` value removes the key. Keys that the call does not name stay as they are.

The server owns `project_config`. MCP keeps no copy between calls. If another writer saves between the read and the save, the last write wins. A server route that composes and saves in one transaction would close that gap, but it would add a route.

## Errors

When the API refuses a call, the error keeps the server's `detail`. `LangflowClient` adds it to the error of its `get`, `post`, `patch`, and `delete` requests, so the tools that use them show the server's reason. Its streaming request and `login` do not, so `run_flow`, `validate_flow`, and `run_assistant` still fail without the detail. For example, a harness save with an invalid hook binding fails with `PATCH /projects/<id> failed (422): Invalid flow bindings. ... flow_bindings.hooks.0: Controlling hooks must stop on failure and cannot run after a model call.` The refusal names the location and the message of each validation error, and never the submitted value.
