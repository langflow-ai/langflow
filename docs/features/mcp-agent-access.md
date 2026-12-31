# Feature: Workspace access for MCP agents and the Langflow Assistant

> Status: Implemented on the 1.15 line, pending review
> Owner: Engineering
> Scope: `lfx-mcp` (stdio and the `/api/v1/agentic/mcp` HTTP mount) and the Langflow Assistant

---

## 1. Overview

Coding agents (Claude Code, Codex, Gemini CLI, Bob) and the Langflow Assistant can now work on what surrounds a flow, not only on the canvas: organize projects, save and restore versions, read run traces, pick models, bind secrets by name, upload and read files, build knowledge bases, schedule flows, run evaluations, and create API keys.

The design is a **minimum set of workflow tools**, not one tool per REST route: 22 new MCP tools cover goals people ask for, grouped into toolsets so an agent loads only what it needs. The Assistant gets five read tools plus four actions (new flow, version restore, API key, schedule) that the person approves in a card.

- **Bounded context:** Agent access (MCP toolkit and Assistant toolkit).
- **Related contexts:** Flows, Flow versions, Tracing, Files, Knowledge bases, Triggers, Evals, API keys. Relationship: Customer-Supplier. Every tool consumes the existing REST API and its route guards; no tool touches the database directly.

---

## 2. Ubiquitous Language Glossary

| Term | Definition | Code Reference |
|---|---|---|
| Tool metadata | The title, behavior hints and toolset of one MCP tool, declared in one table | `TOOL_META`, `ToolMeta` in `lfx/mcp/tool_meta.py` |
| Toolset | A named group of tools an operator turns on with `LANGFLOW_MCP_TOOLSETS`; `read` instead serves every tool that changes nothing, whatever its group | `TOOLSETS`, `READ_ONLY`, `parse_toolsets` in `lfx/mcp/toolsets.py` |
| Default toolsets | `builder` (the original 35 tools) and `core` | `DEFAULT_TOOLSETS` |
| Flow token | The flow's `version_token`, read by `list_flow_versions` and sent as `If-Match` on restore | `restore_flow_version` in `lfx/mcp/tools/versions.py` |
| Flow version | A saved, restorable checkpoint of a flow | `save_flow_version`, `list_flow_versions` |
| Run trace | What one run of a flow did, step by step | `get_flow_trace` in `lfx/mcp/tools/traces.py` |
| Variable binding | A component field pointing at a global variable by name (`load_from_db=True`) | `check_variable_bindings`, `apply_variable_bindings` in `lfx/mcp/tools/variables.py` |
| Loopback client | A REST client built from the caller's own credentials, used in-process | `_loopback_client` in `api/v1/agentic_mcp.py`, `_workspace_client` in `agentic/api/router.py` |
| Workspace tool | An Assistant read tool backed by an MCP tool function | `lfx/mcp/flow_builder_tools/workspace_tools.py` |
| Action proposal | An action the Assistant proposes and the person runs from a card | `propose_action` in `agentic/services/action_events.py`, `AssistantActionCard` |
| Workspace intent | The Assistant intent for workspace reads and actions, routed to the flow-builder toolkit without the canvas guards | `is_workspace_request` in `agentic/services/assistant_service.py` |

---

## 3. Domain Model

No new aggregate or table. The feature adds behavior on top of existing aggregates (Flow, FlowVersion, Trace, File, KnowledgeBase, Trigger, Dataset, Evaluation, ApiKey).

**Invariants**

| Invariant | Guard |
|---|---|
| A restore never overwrites a save made after the agent read the flow | `If-Match` with the flow token; the server answers 409 (`test_restore_conflict_tells_the_agent_to_list_versions_again`) |
| No variable value appears in any tool output | names-only listing and redaction (`test_list_variable_names_never_returns_values`) |
| A path upload reads only the local machine, never the server's disk | `in_http_request()` refusal (`test_paths_are_refused_over_http`) |
| Hidden files, hidden folders and key files are never uploaded | `local_file` (`test_secret_looking_files_are_never_uploaded`; on Windows also the hidden attribute: `test_files_windows_marks_hidden_are_refused`) |
| The tool list does not change during a session | tools removed once at startup (`test_removed_tools_are_neither_listed_nor_callable`) |
| An Assistant action runs only on the person's click | proposals only; headless runs refuse (`test_actions_are_refused_in_headless_runs_with_no_card`) |
| A created API key always expires and is shown once | `create_api_key` body and card (`test_create_api_key_always_sets_an_expiry`) |

**Domain events**

| Event | Trigger | Payload | Consumers |
|---|---|---|---|
| `action_proposal` (SSE) | An Assistant action tool validated a request | `id`, `kind`, `payload` | Assistant panel, which renders an action card |
| `flow_settled` (flow events) | `restore_flow_version` succeeded | flow id | Canvas, which reloads |

---

## 4. Behavior Specifications

```gherkin
Feature: Workspace access for agents
  As a person using a coding agent or the Assistant with Langflow
  I want the agent to organize, undo, debug, automate and evaluate my flows
  So that I do not have to switch to the UI for routine work

  Background:
    Given a running Langflow and an API key for user "Ana"

  Scenario: Undo an agent edit
    Given the agent saved a version of flow "Report" with save_flow_version
    And the agent added a component
    When the agent restores that version with the flow_token from list_flow_versions
    Then the flow equals the saved version
    And Langflow saved the state before the restore as a new version

  Scenario: A save in between blocks the restore
    Given the agent read the versions of flow "Report"
    And someone saved "Report" in the UI
    When the agent restores a version with the old flow_token
    Then the restore fails with a conflict
    And the UI edit is kept

  Scenario: Bind a secret without reading it
    Given a global variable "OPENAI_API_KEY"
    When the agent configures a model component with use_variable {"api_key": "OPENAI_API_KEY"}
    Then the field holds the variable name with load_from_db true
    And no tool output contains the variable's value

  Scenario: A path upload over HTTP is refused
    When an HTTP client calls upload_file with a path
    Then the call fails and no file is read

  Scenario: Schedule a flow
    When the agent calls schedule_flow with interval_minutes 60
    Then the flow has a Schedule Trigger node
    And the trigger is armed and listed by list_triggers
    When the agent calls pause_trigger
    Then the trigger is paused and the node stays

  Scenario: A refused schedule leaves the flow unchanged
    When the agent calls schedule_flow with cron "99 99 * * *"
    Then the call fails with Langflow's reason
    And the flow has no Schedule Trigger node, so a retry works

  Scenario: Eval tools follow the evals flag
    Given the server runs with LANGFLOW_FEATURE_EVALS=false
    Then create_dataset, run_evaluation and get_evaluation_results are not listed

  Scenario: Toolsets keep the default load small
    Given LANGFLOW_API_KEY is unset
    And LANGFLOW_MCP_TOOLSETS is unset
    Then the local server lists 45 tools
    Given LANGFLOW_MCP_TOOLSETS=all
    Then the local server lists 57 tools
    Given LANGFLOW_MCP_TOOLSETS=read
    Then the local server lists the 23 tools that change nothing, and login
    Given LANGFLOW_MCP_TOOLSETS=evalz
    Then the local server stops with the valid toolset names

  Scenario: An API key hides login
    Given LANGFLOW_API_KEY is set
    Then the local server does not list login with any toolsets
    And a call to login fails as an unknown tool
    Given LANGFLOW_API_KEY is unset or blank
    Then login is listed with any toolsets

  Scenario: The agent asks before it removes or overwrites work
    Given the user asks the agent to delete a flow, without confirming the deletion
    Then the agent asks the user to confirm before it calls delete_flow
    And the flow is unchanged until the user answers yes
    And the same holds for remove_component, disconnect_components, update_flow_from_spec, restore_flow_version, and those actions inside batch
    Given the user's message confirms that exact change, such as "I confirm deleting flow X"
    Then the agent calls the tool without asking again

  Scenario: Replicas with a Redis cache share the browser state
    Given two Langflow replicas with LANGFLOW_CACHE_TYPE=redis and the same Redis
    When the flow page polls one replica and the agent calls get_open_flows on the other
    Then the agent sees the open flow
    And a page request made on one replica is taken by a tab polling the other
    And only the first tab takes it

  Scenario: Create an API key from an agent
    When the agent calls create_api_key with expires_in_days 7
    Then a key named "mcp-agent: ... (<UTC date>)" exists and expires in 7 days
    And the HTTP endpoint does not offer create_api_key

  Scenario: The Assistant debugs a run
    Given flow "Echo" ran once
    When the person asks the Assistant why the last run failed
    Then the Assistant reads that run's trace, not its own run

  Scenario: The Assistant proposes an API key
    When the person asks the Assistant for an API key
    Then an action card appears and no key exists yet
    When the person clicks Create Key
    Then the key is shown once in the card and never sent to the model
```

---

## 5. Architecture Decision Records

**ADR-001: Workflow tools, not endpoint wrappers** — Accepted.
Context: these domains expose more than 150 REST routes; published guidance (Anthropic, Block, GitHub, Amplitude, OpenAI) shows that more tools lower selection accuracy and cost context. Decision: one tool per user goal, bundling the calls behind it (create and ingest a knowledge base in one call; upload and attach a file in one call). Consequences: rename, delete and bulk operations stay in the UI and REST.

**ADR-002: Every new tool calls REST through a loopback client** — Accepted.
Context: `lfx` must not import `langflow`, and authorization must stay in one place. Decision: tools call the REST API with the caller's own credentials (env key on stdio; request credentials on the HTTP mount and in the Assistant). Consequences: existing route guards apply unchanged; no schema change.

**ADR-003: Toolsets fixed at startup** — Accepted.
Context: hiding a tool from `tools/list` does not stop a call in SDK 1.30, and the spec forbids a list that changes as a side effect of other calls; GitHub removed its dynamic toolsets. Decision: `LANGFLOW_MCP_TOOLSETS` (`default`, `all`, or names) removes tools before the stdio server starts; an unknown name stops startup; the HTTP mount filters per request and falls back to the default groups on a bad value. Default: `builder` and `core`. Consequences: 45 tools by default, 57 with everything on.

**ADR-004: No confirmation-token parameter** — Accepted.
Context: a confirmation parameter does not protect, because the model sets it. Decision: honest behavior hints on every tool, `If-Match` on restore, and no delete tool. Consequences: clients that honor `destructiveHint` ask the person; Claude Code retries read-only and idempotent tools after a dropped connection, so creation tools are never marked idempotent. Hints alone did not stop an agent whose client runs the tools without asking, and a short request such as "delete flow X" never loads a skill, so the descriptions of the five tools that remove or overwrite work, and of `batch`, tell the model to ask the person first, even when the person asked for the change.

**ADR-005: `create_api_key` is constrained** — Accepted.
Decision: every key expires (1–365 days, default 30), gets a server-set name prefix, is returned once, carries `_meta["anthropic/requiresUserInteraction"]` (Claude Code asks on every call), and is not offered over the HTTP mount until that mount validates `Origin`. A restricted key still cannot mint keys (existing 403).

**ADR-006: Assistant actions are proposals the person runs** — Accepted.
Context: the Assistant must create flows and API keys, but a key in the model's context would end up in transcripts. Decision: action tools validate and emit `action_proposal`; the card's button calls REST with the person's session. Consequences: the key reaches only the person; headless runs (no card) refuse these tools.

**ADR-007: The Assistant restores through the restore route** — Accepted.
Context: reading a version through the API strips API keys from its data, so proposing it as a canvas replacement would drop credentials. Decision: the restore card calls the existing revert path (snapshot, then `activate`).

**ADR-008: A `workspace` intent** — Accepted.
Context: the intent classifier sent these requests to docs Q&A or rejected API keys as off-topic, and the build path fails turns with no canvas change. Decision: a `workspace` intent routes to the flow-builder toolkit without the plan gate or the no-action guard.

**ADR-009: Free text is `str = ""`** — Accepted.
Context: SDK 1.30 parses JSON-looking strings for `str | None` parameters (`{"a": 1}` becomes a dict and fails validation). Decision: new tools type free text as plain `str` with an empty default.

---

## 6. Technical Specification

**Dependencies:** `mcp` 1.30 (FastMCP), `httpx`, existing REST routes. No new package.

**MCP tools added**

| Tool | Group | REST calls | Hints |
|---|---|---|---|
| `create_project` | core | `POST /api/v1/projects/` | write |
| `save_flow_version` | core | `POST /api/v1/flows/{id}/versions/` | write, destructive (prunes versions past the per-flow limit) |
| `list_flow_versions` | core | `GET /api/v1/flows/{id}`, `GET .../versions/` | read-only |
| `restore_flow_version` | core | `POST .../versions/{vid}/activate` with `If-Match` | destructive |
| `get_flow_trace` | core | `GET /api/v1/monitor/traces`, `GET .../{trace_id}`; `GET /flows/{id}` when the flow has no traces or a run carries an Assistant run name | read-only |
| `list_models` | core | `GET /api/v1/models`, `GET /api/v1/models/enabled_models` (drops language models the user turned off) | read-only |
| `list_variable_names` | core | `GET /api/v1/variables/` (values dropped) | read-only |
| `scan_flow_security` | core | `GET /api/v1/flows/{id}`; `GET /api/v1/version` and `GET /api/v1/config` when readable | read-only |
| `upload_file` | data | `GET /api/v1/config`, `POST /api/v2/files`; attach: `GET`/`PATCH /flows/{id}` with `If-Match`; a save made in between is kept and the attach is applied once more over it, then fails with 409 | write |
| `list_files` | data | `GET /api/v2/files` | read-only |
| `read_file` | data | `GET /api/v2/files/{id}` (streamed, capped) | read-only |
| `create_knowledge_base` | data | `GET /api/v1/models` (embedding check), `POST /api/v1/knowledge_bases/`, `POST .../{kb}/ingest`; `DELETE .../{kb}` when ingestion cannot start | write, open world (embedding provider) |
| `get_knowledge_base` | data | `GET .../{kb}`, `GET .../{kb}/runs` | read-only |
| `schedule_flow` | automation | add a `ScheduleTrigger` node left of the flow, configure it, `GET /triggers`, `POST /triggers/{id}/enable`; removes the node and deletes its trigger when Langflow refuses the schedule, and returns `warning` when a concurrent edit dropped or duplicated the node | write, open world |
| `list_triggers` | automation | `GET /api/v1/triggers` | read-only |
| `pause_trigger` | automation | `POST /api/v1/triggers/{id}/disable` | idempotent write |
| `create_dataset` | evals | `POST /api/v1/datasets/`, `POST .../{id}/items` | write |
| `run_evaluation` | evals | `POST /api/v1/evaluations?run=true` | write, open world |
| `get_evaluation_results` | evals | `GET /api/v1/evaluation-runs/{id}`, `.../results` | read-only |
| `create_api_key` | access | `POST /api/v1/api_key/` | write, asks every time |

`scan_flow_security` comes with the `security_review` prompt and the `langflow://security/checklist` resource on the local server; see `flow-security-scan.md`.

`configure_component` gains an optional `use_variable` (`{field: variable_name}`) and accepts `params` or `use_variable`.

**Limits:** `read_file` windows of at most 40,000 characters with `next_offset`, over the first 8 MB of a file; uploads checked against the server's `max_file_size_upload` before reading, and a knowledge base call's files together too; at most 20 files per knowledge base call; knowledge base names follow the server's rule (3+ characters, no `/`, `\`, NUL, `.` or `..`), files must be a type the UI accepts, the embedding provider and model must be configured, and chunks are checked before anything is created (size 1–10,000, overlap 0–5,000 and not above the size); trace text clipped (400 characters concise, 1,500 detailed), at most 100 steps and 100 failed step names, failures found at any depth; dataset calls take 1–200 items.

**Error handling**

| Condition | Message the agent sees | Recovery |
|---|---|---|
| Malformed id | `<field> must be a UUID` | Use the id a listing returned |
| 404 | Not found, or not visible to this user | Check the id and the user |
| Restore 409 | The flow changed after you read its versions | Call `list_flow_versions` again |
| Path over HTTP | `path is only accepted by the local (stdio) server` | Send text content |
| Evals 404, or 405 on a write when Langflow serves its UI | Not found, or evals are turned off (`LANGFLOW_FEATURE_EVALS`) | Turn evals on or use another server |
| Restricted key on `create_api_key` | This API key cannot create keys | Use an unrestricted key |
| Unknown toolset | `LANGFLOW_MCP_TOOLSETS: unknown toolset(s) [...]` | Fix the value |

**Assistant**

- Read tools: `get_flow_trace`, `list_flow_versions`, `list_models`, `list_files`, `get_knowledge_base`, bound to a loopback client by `/assist/stream` and `/assist/run`.
- Action tools: `propose_new_flow`, `propose_restore`, `propose_api_key`, `propose_schedule`, emitting `action_proposal` SSE events.
- `propose_schedule` checks the timing with the same rules as `schedule_flow` and refuses a flow that already has a schedule. The card's button saves the canvas and calls `POST /api/v1/agentic/actions/schedule`, which runs the MCP `schedule_flow` in loopback with the person's credentials, so the MCP and the Assistant share one scheduling path. That loopback client posts no flow events, so the canvas does not show the "Agent:" banner that an outside MCP agent triggers. The route answers with a `detail.code`: 400 `already_scheduled` or `invalid_schedule`, 404 `not_found` (also for a 401 or 403 behind it, which the UI would treat as a lost session), and `schedule_failed` with 409 when Langflow refuses the schedule or 502 when Langflow fails. A timing only the server can check, such as the cron `99 99 * * *`, is `invalid_schedule`: Langflow records `invalid_cron` (or another timing code) on the new trigger, and `schedule_flow` raises an input error after it removes the node. When Langflow serves its UI, a 404 with a dict detail keeps `detail` and copies its fields to the top level. The card shows its own translated text for each code, locks the canvas while the server edits the flow, and then pans to the Schedule component without changing the zoom; when the flow already has a schedule, it loads that one into the canvas. When `propose_schedule` turns a request down, the model's explanation is the answer: the no-action guard does not replace it with a "no canvas actions" error. A retried attempt starts without that refusal. The intent classifier treats a scheduling request as `workspace`; without that, some models answered as a question that Langflow cannot schedule flows.
- `get_flow_trace` skips the Assistant's own runs (`Assistant Flow`, `translation_flow.py`, `flow_builder_assistant`), which Langflow records under the flow being edited, unless the flow itself has one of those names. A tool call that fails inside an Agent is a failed step: component tools handle their own errors, so LangChain ends them through `on_tool_end` with a `ToolMessage` whose status is `error`, and the native tracer records that span as an error. It looks through up to 200 of the flow's latest traces for a run of the flow itself. Steps share a 40,000-character detail budget: later steps keep their name, status, and a short error, and the result says `details_truncated`.
- `propose_new_flow` refuses a spec that changes a component's code: the card lists component types, not code. `propose_api_key` names keys `langflow-assistant: <label> (<UTC date>)`, and the card says the key has the account's full access.
- A workspace turn gets a read-only toolkit: no tool that edits the canvas, runs the flow, or writes files. It takes no restore point, so a restore card never offers a snapshot of the current state, and the last edit keeps its Revert button.
- A card already shown is not shown again when a malformed tool call makes the model retry, and a card queued before a failure still reaches the UI.

**Naming rule:** after release, a tool name does not change. A rename keeps the old name as a deprecated alias.

---

## 7. Observability

- **Telemetry:** every `lfx-mcp` tool call reports the tool name, success, duration and error type to Segment unless `DO_NOT_TRACK` is set. No arguments or results are sent.
- **Logs:** `lfx-mcp: server config unavailable at startup` (debug) when evals cannot be checked; `assistant <tool> failed: <ExceptionType>` (warning) from workspace tools; HTTP mount warning on a bad `LANGFLOW_MCP_TOOLSETS`.
- **Metrics and alert thresholds:** TBD. No new metric is emitted.

---

## 8. Deployment & Rollback

| Setting | Purpose | Default | Rollout |
|---|---|---|---|
| `LANGFLOW_MCP_TOOLSETS` | Tool groups served (stdio env or server env for HTTP) | `default` (`builder`, `core`) | Turn on groups per client |
| `LANGFLOW_FEATURE_EVALS` | Existing evals flag; hides the eval tools when false | `true` | Unchanged |

- **Migrations:** none.
- **Rollback:** revert the feature commits; no data migration to undo. API keys created through the feature stay until they expire or are deleted in Settings > API Keys.
- **Smoke tests:**
  - [ ] Without an API key, `lfx-mcp` lists 45 tools by default and 57 with `LANGFLOW_MCP_TOOLSETS=all`; with `LANGFLOW_API_KEY` set, it lists one fewer, without `login`
  - [ ] Save, edit, restore a flow version; a UI save in between returns a conflict
  - [ ] Upload a file with `attach_to_*` and build the flow
  - [ ] `schedule_flow` with an interval runs the flow; `pause_trigger` stops it
  - [ ] An evaluation on an echo flow scores 2/2 with `exact_match`
  - [ ] The Assistant answers "why did the last run fail?" from the trace
  - [ ] The Assistant's API key card creates a key only on click

---

## 9. Architecture Diagrams

```mermaid
C4Context
  title Workspace access for agents
  Person(person, "Langflow user")
  System_Ext(agent, "Coding agent", "Claude Code, Codex, Gemini CLI, Bob")
  System(langflow, "Langflow", "REST API, Assistant, canvas")
  Rel(person, agent, "Asks for work")
  Rel(agent, langflow, "MCP tools over stdio (lfx-mcp) or HTTP")
  Rel(person, langflow, "Approves Assistant action cards")
```

```mermaid
C4Container
  title Containers
  Container(lfxmcp, "lfx-mcp", "Python, FastMCP", "Tools, toolsets, metadata")
  Container(mount, "HTTP MCP mount", "FastAPI", "/api/v1/agentic/mcp")
  Container(assistant, "Assistant", "FastAPI + agent", "Workspace and action tools")
  Container(api, "REST API", "FastAPI", "Route guards decide access")
  ContainerDb(db, "Database", "SQLite or PostgreSQL")
  Container(panel, "Assistant panel", "React", "Action cards")
  Rel(lfxmcp, api, "REST with the user's key")
  Rel(mount, api, "Loopback REST with the caller's credentials")
  Rel(assistant, api, "Loopback REST with the caller's credentials")
  Rel(assistant, panel, "action_proposal SSE")
  Rel(panel, api, "Runs the approved action")
  Rel(api, db, "SQL")
```

---

## 10. Platform Compatibility

| Platform | Status |
|---|---|
| macOS, Linux | Supported; validated live on macOS against SQLite and PostgreSQL 17 |
| Windows | Validated live on Windows 11 against SQLite: paths with spaces, accents, 8.3 short names, junctions, `::$DATA` and trailing dots resolve before the checks; UNC and device paths are refused; CRLF text reads back as stored. Files and folders with the hidden attribute are refused like dot-folders. The home's `AppData\Local\Temp` is accepted, as `/tmp` is on Linux |
| Docker, Desktop | The tools only call the REST API by URL, so they behave the same; validated live against the `full` image with PostgreSQL |
| Kubernetes | Validated live on kind with two replicas behind a Service: the HTTP endpoint is stateless, so calls can land on any pod. Files (under `LANGFLOW_CONFIG_DIR`) and knowledge bases (under `LANGFLOW_KNOWLEDGE_BASES_DIR`, default `~/.langflow/knowledge_bases`) live on a pod's disk, so with more than one replica both folders need shared storage (S3 storage for files, or a shared volume), as uploads in the UI do. With both folders on one shared volume, every scenario passed on two replicas. Langflow keeps the flows open in the browser, the page requests, and the agent events in an event store. Without Redis it is a SQLite file under each pod's `LANGFLOW_CACHE_DIR`, so with two replicas `get_open_flows` found the open flow 4 times out of 6 and `open_page` reached the tab 5 times out of 6. With `LANGFLOW_CACHE_TYPE=redis`, which the production profile already expects for several replicas, the store lives in that Redis and every replica sees it: validated with two Langflow processes on one database and a real Redis; the retest on Kubernetes waits for an image with the change. Without Redis, a `LANGFLOW_CACHE_DIR` on one shared `hostPath` volume also works (12 of 12), on one node only: SQLite's write-ahead log does not work over a network file system |
| `lfx serve` | Not applicable: it has no projects, versions, files, knowledge, triggers or evals API |

CI covers the new code with the `lfx` MCP unit suite, the HTTP mount tests, the Assistant suite, Jest (action card and hook) and a Playwright spec (`assistant-action-cards.spec.ts`).
