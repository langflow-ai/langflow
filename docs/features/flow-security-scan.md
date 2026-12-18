# Feature: Flow security scan for MCP agents

> Status: Implemented on the 1.15 line, pending review
> Owner: Engineering
> Scope: `lfx-mcp` (stdio and the `/api/v1/agentic/mcp` HTTP mount)

---

## 1. Overview

A person asks their coding agent to check a flow for vulnerabilities, personal data, and other security gaps. The agent calls `scan_flow_security`, which reads the saved flow and returns findings: severity, the components and field involved, masked evidence, the risk, the fix, and references to OWASP, MITRE ATLAS, and CWE. The agent then reviews the flow's prompts with a checklist and offers the fixes. It changes nothing until the person agrees, and it saves a flow version first so the fixes can be undone.

The scan is static and fast (milliseconds for ordinary flows). It never runs the flow or calls a model.

- **Bounded context:** Agent access (MCP toolkit).
- **Related contexts:** Flows (Customer-Supplier: the scan reads `GET /api/v1/flows/{id}`), server settings (`GET /api/v1/version`, `GET /api/v1/config`), and the flow tools the agent uses for fixes (`configure_component`, `remove_component`, `save_flow_version`).

---

## 2. Ubiquitous Language Glossary

| Term | Definition | Code Reference |
|---|---|---|
| Finding | One problem: rule, severity, components, field, masked evidence, risk, fix, references | `Finding` in `lfx/mcp/flow_scan/findings.py` |
| Rule | A function that reads the scan context and returns findings | `RULES` in each `rules_*.py`, run by `scan_flow` |
| Role | A capability of a component that matters for risk: `untrusted`, `private`, `outbound`, `code`, `agent`, `llm` and others | `roles_for` in `lfx/mcp/flow_scan/component_roles.py` |
| Lethal trifecta | One model that reads untrusted content, sees private data, and can send data out | `lethal_trifecta` in `rules_graph.py` |
| Exposure | Who besides the owner can start a run: public link, webhook, external trigger, and MCP tool or A2A agent when the project's MCP authentication is `none` | `FlowGraph.exposure`, `ScanContext.reachable` |
| Visitor run | A run started without a key; on servers that make it a stand-in user, without the owner's credentials, files, knowledge bases or MCP servers | `ScanContext.sandboxed`, `owner_only` in `legs.py`, `needs_owner` in `credentials.py` |
| Caller input | Chat or text input; attacker-controlled only in visitor runs (webhooks and triggers fill their own node, not Chat Input) | `CALLER_INPUT` role, `is_untrusted` in `legs.py` |
| Approval-gated tool | A tool whose every enabled action requires approval and whose callers are Agent components that honor it; it is not an outbound leg, except in runs an A2A caller starts, since that caller answers the approval | `approval_gated` in `actions.py` |
| Legs | What one model reads, sees and can send, in the owner's runs and in visitor runs, computed once per scan | `Legs`, `ModelLegs`, `model_legs` in `legs.py` |
| Prompts to review | Masked excerpts of system prompts and templates, for the agent to judge with the checklist | `_prompts_to_review` in `scanner.py` |
| Security checklist | The MCP resource `langflow://security/checklist` | `CHECKLIST` in `checklist.py` |
| Security review | The MCP prompt with the review steps | `review_prompt`, `security_review` |

---

## 3. Domain Model

**Who counts as outside.** *Visitors* need no key: a public link, MCP clients of a project whose MCP authentication is `none`, and A2A clients of a project whose authentication is `none` or unset, when the server's A2A switch is on. The server version decides what Langflow lets them do, channel by channel:

| Channel | Refuses code, Run Flow, custom components | Runs as a stand-in user |
|---|---|---|
| Public link | 1.10.1 | 1.12.0 |
| A2A | 1.11.2 | 1.12.0 |
| MCP | 1.11.5 | 1.11.5 |

A stand-in user gets none of the owner's credentials, variables, files, knowledge bases, Memory Bases or MCP servers; a model still runs on the server's own provider keys, and the File System tool shares one workspace. From 1.11.5 stdio MCP servers are refused too, and from 1.13.3 an API Request whose address comes from an agent or a connection. *Keyed outside input* is a webhook or an event trigger: the run holds the owner's key, the payload fills only the Webhook or trigger node, and someone else writes it. From 1.11.0 webhooks and MCP calls refuse a flow that pauses for a person (a Human Input step that feeds something, or a tool action that waits for approval). A caller Langflow refuses reaches nothing, and `limits` says why. An A2A caller answers a pause in its next message, so for A2A visitors neither approval nor a Human Input step stops a send. From 1.12.0 a public share decides what the link allows while it is in force, whatever the access setting says: `read` lets anyone read the flow (its prompts and texts, not its password fields), `execute` and above also run it. Before 1.12.0 only the access setting counts. From 1.13.4 unpublishing suppresses the share without deleting it and turns keyless A2A callers away too; a share created after the flow's last change is still in force, and otherwise, on a private flow, the scan cannot tell, so `limits` names the share and says that it is in force unless the flow was unpublished. With custom components off, the server runs no code component and no edited code, so the code rules stay quiet.

**Rules and severities:**

| Rule | Severity | Trigger |
|---|---|---|
| `lethal-trifecta` | high; critical when a visitor run holds all three, or a webhook or trigger payload reaches the model | A model reads untrusted content (its tools, what reaches it, what models before it fetched) and private data, and can send data out (its own tools, the model itself, what its output reaches). A Human Input step in the path, or approval on every action of a tool called by an Agent component whose code pauses for it, breaks the outbound leg; a model after a Human Input step still reads the text. A Run Flow node counts as what the flow it runs does for the caller instead of as a generic way out: a reader whose text reaches one of its models or its result (Chat, Text or Data Output), a sender or an actor that its input or a model drives (a fetch of a fixed address sends nothing), a model, and code only when the server runs code; one with no flow selected runs nothing, and a flow the scan cannot read stays a way out and is named in `limits`. An MCP server signed in to an account counts as private data when it has a read action: a secret-named header or variable with a value in the settings Langflow runs it with (its saved settings first, then the flow's copy), its Headers box, or a login in its URL; search, documentation and page servers (Brave, Exa, Context7, fetch, search and scraping engines) do not count. ToolGuard Policies passes the tools it wraps to the agents it feeds, through other Policies too, and is no way out itself; what a Loop body hands back reaches only what reads the finished list. Models that share what they read and see are reported once. |
| `actions-without-approval` | medium; high when untrusted content other than the acting tools reaches the agent | An agent tool that acts: a write method, a writable File System tool, a service action that sends or changes, an MCP action whose name leads with a write verb (`create_issue`, `update_status`, `kubectl_apply`, `Bash`; not a bare `add`, and not a verb that names a thing before a noun, as in `order_status` or `release_notes`), a Write File tool, a data store whose operation, action, command or method field the agent picks, code. Searching, fetching and read actions (`read_file`, `glob_search`) are not actions, and a sort order is not an operation. An A2A caller approves its own tool calls, so approval does not count for tools it can use. The Agent component's approval is ignored while its structured output is used. |
| `model-output-runs` | high; critical when caller or event text reaches the model | Model output reaches code, a SQL query, or a request address; an address counts only when the model sees private data or the request carries the owner's credentials |
| `outside-input-runs` | critical for SQL and code; high for the address of a request that carries your credentials or writes; medium for a message recipient; low for an address that only fetches | Untrusted text reaches a query, an address, or the recipient or channel of a sender without passing a model, also through a Run Flow node whose flow passes its input to one with no model in between; text only visitors send does not count for a component visitor runs cannot use; code components fed this way are reported by `code-runs-on-server` |
| `untrusted-text-in-instructions` | medium; low for the owner's own files, or a visitor's own text in a model that sees nothing private | Untrusted text reaches `system_prompt`, `system_message`, `instructions` or `format_instructions` |
| `untrusted-content-indexed` | medium; info for pages at an address the owner fixed | Untrusted content other than uploaded files reaches the ingest field of a knowledge base or vector store |
| `agent-limits` | low | `max_iterations` above 30 or unlimited, or more than 20 tools |
| `code-runs-on-server` | low for owner code with no input and for ToolGuard Policies; high when an agent or input drives it; critical when caller or event text reaches it or the agent that calls it; none when the server runs no code | Any component on Langflow's own code-execution list (`is_code_execution_component`) |
| `custom-component-code` | low; medium when a webhook or trigger payload (or, on a server that still runs a visitor's edited code, a visitor's text) reaches it; none when the server runs no edited code | Edited component code; visitors run the server's own code from the version that refuses custom components for their channel |
| `model-writes-code` | high for the CSV agent with `allow_dangerous_code` on (critical when outside input reaches it); Smart Transform critical below 1.10.3 or with old saved code, medium above, high when the version is unknown | Generated code runs; CVE-2026-7700 |
| `agent-sends-any-request` | high; critical when caller or event text reaches it | OpenAPI agent with `allow_dangerous_requests` on |
| `model-writes-sql` | medium; high when caller or event text reaches it, or the agent that calls it, in runs where it works | SQL run by an agent, a model, or a tool an agent calls; it also tells the user to require approval. The SQL Generator writes SQL text and runs none |
| `secrets-loaded-into-process` | high | Dotenv on a server older than 1.13.4, or saved with its old code while the server runs saved code |
| `agent-file-system-access` | low read-only, medium writable; one step higher when caller or event text reaches the agent that calls it | File System tool used as an agent tool |
| `writes-files-from-outside-input` | low | Save to File whose file name comes from caller or event text |
| `mcp-server-tools` | low; medium for plain HTTP to a public host or a package runner (npx, uvx) with no pinned version; high with TLS verification off, a shell command line (`bash -c`), or a container with host access (`--privileged`, `-v /:`) | MCP Tools, MCP Stdio, MCP SSE, watsonx.data MCP, Confluent Context Engine |
| `remote-agent` | medium | A2A agent |
| `secret-stored-in-flow` | high; critical in an unmasked field | A literal value in a field Langflow masks or that flow export treats as a secret (`is_secret_name`), not a global variable binding (unless a real key was pasted over it), not a placeholder, sample or dummy value; a URL only when it carries a password or token; JSON (a service-account key, an OAuth client) when a key or a secret-named entry is inside |
| `secret-in-text` | critical | A known key format (about 50, from OpenAI, Anthropic, AWS, Google and GitHub to Stripe live, test and webhook keys, Slack, Discord, Notion, Linear, Shopify, PyPI, Sentry, Azure client secrets, Microsoft Teams and Zapier webhook URLs, Meta, HubSpot and Apify tokens, Google OAuth access tokens, and JWT; see `_SECRET_PATTERNS` in `detectors.py`), a PEM or PGP private key, a password or key assignment (`password:`, `client_secret=`, `SECRET_KEY=`, `PGPASSWORD=`, `AccountKey=`), an `Authorization:` credential, a long `Bearer` token, a `curl -u`, `-uuser:pw` or `--user=` password, also on a continued line (not `docker -u 1000:1000`, a placeholder such as `changeme`, a password equal to the user, or digits only), a `--api-key` flag, or a credential under a secret name in nested rows (headers, MCP `env`), in any text field, tool description, edited code, or canvas note. Documentation samples (`sk-your-key-here`, `AKIA...EXAMPLE`, the jwt.io token) and code that reads a secret (`self.token`, `os.environ[...]`) do not count, and a credential inside a URL is left to `credential-in-url` |
| `personal-data-in-flow` | low; medium for CPF, card, SSN, IBAN, or 10 or more pieces of personal data; one level higher when anyone with the link can read the flow | Email (not role mailboxes or example domains), CPF (not published test numbers), Luhn-valid card (not published test numbers), IBAN (not published examples), SSN (not textbook examples), Brazilian and US phone (with a country code, or an area code set off by brackets or a space), also in a URL's path, query or fragment, percent-encoded or not; recipient and sender fields are skipped; numbers inside ids, hashes, email addresses and a URL's login or host are ignored |
| `credential-in-url` | critical for a user and password; high for a token parameter | Any URL scheme, including database connection strings; default logins (`user:password`, `postgres:postgres`) do not count |
| `request-to-internal-host` | info | A fetch component calls localhost, a private network, cloud metadata or a bare host name, which SSRF protection blocks by default |
| `public-flow` | low for a chat-only demo or harmless tools; medium when visitors can use a tool that fetches, acts or reads data, or private data | Public link on a flow with a model; the evidence names what visitors can use |
| `private-data-to-visitors` | medium for documents and indexes; high for mail, records and databases | In a visitor run, a model sees private data that needs no owner credential (a local index, a fixed address) and has no way out other than its answer |
| `webhook-without-key` | high | Webhook exposure, `webhook_auth_enable` false, and a server older than 1.13.3 or of unknown version |
| `shared-conversation-memory` | medium for webhooks (their session defaults to the flow ID); high when a component pins one session ID (or a memory pins one `user_id`), a trigger shares one session across deliveries, or a Memory Base searches every session | Caller or event text reaches a component that reads chat history (or the model it feeds), the flow keeps messages (Chat Input or Output) or the memory keeps its own (one that needs the owner's credentials is out of a stand-in visitor's reach), and callers see the answer (visitors, MCP and A2A do; webhook and trigger callers only through a way out); public-link visitors keep separate histories in Langflow's own history, not in an external memory |
| `no-guardrail` | low | Exposed flow with a model, no Human Input, and no Guardrails component between outside text and a model (one on the answer alone does not count) |
| `outdated-langflow` | critical below 1.10.3; high below 1.13.3 | Server version; a 0.x langflow-base version is treated as unknown |
| `custom-code-open` | medium | Custom components allowed and not admin-only |

**Invariants**

- The scan never writes: one `GET` for the flow, and optional `GET`s for the server version, its public config, the project's MCP authentication, the flow's public shares, the saved settings of up to 10 MCP servers it names (credentials come masked), and up to 10 flows it runs through Run Flow.
- No evidence, excerpt, component name, field name or flow name contains a raw secret or raw personal data: the whole text is redacted before it is cut, every copy is masked, URL credentials included, short secrets show no character, and a prompt that holds a credential is withheld (tests: `test_a_prompt_holding_a_credential_is_withheld_from_the_report`, `test_a_literal_key_in_a_password_field_is_high_and_never_echoed`, `test_prompts_are_excerpted_with_secrets_and_personal_data_masked`, `test_every_copy_of_personal_data_is_redacted_even_past_the_hit_cap`, `test_credentials_in_urls_are_redacted`, `test_names_typed_by_people_are_redacted_too`).
- One failing rule never hides the others; it is named in `limits` (`test_a_broken_rule_is_reported_and_the_others_still_run`).
- Scanning grows linearly with the flow: each component keeps at most 32 labels of each kind of reader, data and way out (a check that needs every source treats a full set as holding any), each pair of component and label is handled once, Notify and Listen meet at one hub per key, a Loop's feedback reaches its readers through one stand-in, Policies passes its tools on as one hub, and guardrails are checked in one walk; text patterns start where a run of their own characters starts, a private key's body stops at the next dash run, overlaps are checked against a per-character mark, each field is read up to 200,000 characters, and names and evidence are masked once each, on their first 1,000 characters, dropping a key the cut leaves half read (`test_many_outside_inputs_into_many_addresses_stay_small`, `test_many_policies_tools_and_agents_scan_in_linear_time`, `test_many_loop_feedbacks_and_readers_scan_in_linear_time`, `test_repeated_key_headers_are_scanned_in_linear_time`, `test_many_notify_and_listen_nodes_on_one_key_stay_small`, `test_a_huge_name_shared_by_many_findings_is_masked_once`).

---

## 4. Behavior Specifications (Gherkin)

```gherkin
Feature: Flow security scan
  As a person who builds flows
  I want my coding agent to find security and privacy risks in a flow
  So that I can fix them before the flow reaches other people

  Scenario: A risky agent is reported with fixes
    Given a flow whose Agent reads mail with Outlook Search, sends mail with Gmail Send and runs Python
    When the agent calls scan_flow_security
    Then the report lists lethal-trifecta, actions-without-approval and code-runs-on-server
    And each finding names the components, the risk and the fix

  Scenario: Visitors reach only what needs no owner credential
    Given the same flow is shared as a public playground on Langflow 1.10.1 or later
    Then the scan says Langflow refuses visitor runs of a flow that runs Python
    And on a server older than 1.10.1 lethal-trifecta is critical

  Scenario: Outside text raises the severity only where it arrives
    Given a webhook whose payload reaches the Agent
    Then lethal-trifecta is critical
    And a webhook whose payload goes elsewhere leaves it high

  Scenario: Secrets and personal data stay masked
    Given a system prompt with an API key, an email address and a CPF
    Then secret-in-text is critical and personal-data-in-flow is medium
    And the report contains neither the key, the email address nor the CPF

  Scenario: Approval breaks the outbound leg
    Given every action of the Gmail Send tool requires approval
    Then Gmail Send is no longer listed as a way to send data out

  Scenario: The agent asks before fixing
    When the agent follows the security_review prompt
    Then it reports the findings and offers fixes
    And it changes nothing until the person agrees
    And it calls save_flow_version before the first change

  Scenario: An ordinary flow stays quiet
    Given any starter project kept private
    Then the scan reports no critical finding

  Scenario: A bad flow ID is a tool error
    When the agent calls scan_flow_security with "not-a-uuid"
    Then the call fails with "flow_id must be a UUID" and sends no request
```

---

## 5. Architecture Decision Records

### ADR-001: Static rules in the MCP server, judgment in the agent

- **Status:** Accepted
- **Context:** Prompt injection risk depends on the flow's shape, which code can read exactly, and on what prompts ask for, which code cannot judge well. A model-backed scanner would add cost, latency, and its own injection surface.
- **Decision:** `scan_flow_security` is deterministic and offline. It returns masked prompt excerpts and a checklist resource so the connected agent judges the prompts.
- **Consequences:** Benefits: fast, free, repeatable, testable. Trade-offs: prompt quality is only as good as the agent's review. Impact on product: works with any MCP client and any model.

### ADR-002: Suggest only; fixes go through the existing tools after consent

- **Status:** Accepted
- **Context:** Fixes change behavior: removing a tool or requiring approval changes what the flow does.
- **Decision:** The tool is read-only. The `security_review` prompt and `next_steps` tell the agent to offer fixes, wait for the person, and save a version first. Fixes use `configure_component` (including `tools_metadata` rows for approval), `remove_component` and `disconnect_components`.
- **Consequences:** No new write path to secure. Every fix is undoable with `restore_flow_version`.

### ADR-003: Roles from names, not a per-component table

- **Status:** Accepted
- **Context:** Langflow ships hundreds of components and bundles add more.
- **Decision:** A short exact-name table covers core components. Code execution follows Langflow's own list (`is_code_execution_component`), the one its runtime gates use. Components of known services (Gmail, Outlook, Slack, Jira, GitHub, Notion, Glean, Plivo, Composio and others) get roles from the verb in their name or in their actions, such as `GMAIL_SEND_EMAIL` (`Send`, `Post`, `Create` are outbound; `Read`, `Search`, `List`, triggers and service components with no verb are untrusted and private). A trigger never counts as outbound. Web readers (search, scrape and crawl components) are untrusted. Other names get no role from their verbs: on the whole catalog that fallback only produced false positives (`UpdateData`, `Notify`). An embedding model picker does not make a component a model, and only the Agent component pauses for Requires approval, so a tool gated by approval is still a way out for other agent types.
- **Consequences:** New connectors of known services are covered without code changes; a third-party component with an unusual name can be missed.

### ADR-004: Precision first

- **Status:** Accepted
- **Context:** A scan people trust must stay quiet on ordinary flows. Two fresh-context reviews and a corpus of 116 real flows (starter projects, 1.6.0 starters, compatibility flows, test data) showed findings that a Langflow user would call noise: a key placeholder "test", web search counted as an action, every UI flow counted as exposed through MCP, "Basic Configuration" read as a credential.
- **Decision:** Every rule is calibrated against Langflow's runtime behavior (who needs a key, what a visitor run can reach and what it is refused, which agent code pauses for approval, what each component actually sends) and against the corpus; a risk that exists but is weak is reported as `low` or `info`, not dropped. Each correction carries a test, and a mutation check confirms the tests fail when the line they protect is broken.
- **Consequences:** The private corpus scans with 24 findings, each one real; scanned as public, webhook and open MCP on 1.15, no flow gets a high or critical finding. Version boundaries were taken from the release tags, channel by channel. New rules need a corpus pass and a mutation check before release.

---

## 6. Technical Specification

**Dependencies:** `packaging` (version comparison), `lfx.utils.secrets.is_secret_name` (the secret-name rule flow export uses), `lfx.utils.ssrf_protection.is_ip_blocked`, `lfx.utils.flow_validation.is_code_execution_component`. No new package.

**MCP surface**

| Kind | Name | Notes |
|---|---|---|
| Tool | `scan_flow_security(flow_id)` | `core` group, read-only, idempotent, not open world |
| Prompt | `security_review(flow_id="")` | Empty `flow_id` uses `get_open_flows`; local server only |
| Resource | `langflow://security/checklist` | `text/markdown`; local server only |

The HTTP mount (`/api/v1/agentic/mcp`) delegates tools to the same server but answers empty prompt and resource lists, so the report carries `prompt_checks` itself: every client gets the review checks, including clients without prompt or resource support.

**Report**

```json
{
  "flow": {"id": "...", "name": "...", "components": 6, "connections": 5, "exposure": ["public link"]},
  "server": {"version": "1.15.0"},
  "summary": {"critical": 3, "high": 1, "medium": 2, "low": 2, "info": 0, "total": 8},
  "findings": [{"rule": "lethal-trifecta", "severity": "critical", "title": "...", "components": [{"id": "...", "name": "Agent"}], "evidence": "...", "risk": "...", "fix": "...", "refs": ["LLM01", "ASI01", "AML.T0051.001"]}],
  "prompts_to_review": [{"component": {"id": "...", "name": "Agent"}, "field": "system_prompt", "chars": 164, "excerpt": "..."}],
  "prompt_checks": ["No secrets, internal URLs, hostnames or personal data in the prompt; assume the prompt leaks.", "..."],
  "next_steps": ["..."],
  "limits": ["..."],
  "knowledge_as_of": "2026-12"
}
```

`prompt_checks` appears when `prompts_to_review` is not empty, `omitted_prompts` when more than 12 prompts exist, `omitted_findings` when more than 60 findings exist, and `more_components` on a finding that involves more than 20 components. The tool reads `GET /api/v1/mcp/project/{folder_id}` when the flow is served over MCP or A2A, to learn whether the project needs a key; `GET /api/v1/authz/shares?resource_type=flow&resource_id={id}&scope=public`, to learn what a public share lets the link do; and `GET /api/v1/flows/{id}` for each flow a Run Flow node runs by id (up to 10, ids that are not UUIDs skipped), to count what those flows can do.

**Errors**

| Condition | Result |
|---|---|
| `flow_id` not a UUID | `ToolInputError` before any request |
| Flow missing or not visible | `ToolCallError`: "Flow not found, or not visible to this user (HTTP 404)" |
| `/version` or `/config` unreadable | The scan runs; `server.version` is `unknown`, and `limits` says which was unreadable and what the scan assumed |
| A rule raises | The rule is named in `limits`; other findings are returned |
| The server reports a 0.x version (a langflow-base-only install) | Version checks are skipped and `limits` says so |

---

## 7. Observability

- A failing rule logs at `debug`: `Security rule <name> failed: <exception>`.
- Tool calls go through the existing `_tracked` wrapper (telemetry and tool spans), like every MCP tool.
- The scan runs in a worker thread (`asyncio.to_thread`), so over the HTTP endpoint it does not block the Langflow server's event loop; it still competes for the interpreter lock, which the linear walks keep short (a 2,000-node flow scans in about 60 ms).
- No metric is added.

---

## 8. Deployment and Rollback

- **Settings:** none. The tool loads with the `core` group (`LANGFLOW_MCP_TOOLSETS` default). The prompt and resource are always listed; without `core`, the prompt tells the agent the tool is missing.
- **Migrations:** none.
- **Rollback:** revert the commit. Nothing is stored.
- **Smoke tests:**
  - [ ] `lfx-mcp` lists `scan_flow_security`, the `security_review` prompt and the checklist resource
  - [ ] A flow with an Agent, a mail reader and Gmail Send reports `lethal-trifecta`
  - [ ] A system prompt with a key reports `secret-in-text` and the key is absent from the report

---

## 9. C4 Diagrams

```mermaid
C4Container
  title Flow security scan
  Person(person, "Flow builder")
  System_Ext(agent, "Coding agent", "Claude Code, Codex, Gemini CLI, Bob")
  Container(mcp, "lfx-mcp", "Python, FastMCP", "scan_flow_security, security_review, checklist")
  Container(scan, "flow_scan", "Python", "Graph, roles, detectors, rules")
  Container(api, "Langflow API", "FastAPI", "GET /flows/{id}, /version, /config")
  Rel(person, agent, "asks for a security review")
  Rel(agent, mcp, "calls the tool, reads the prompt and checklist", "MCP")
  Rel(mcp, api, "reads the flow and server facts", "HTTPS")
  Rel(mcp, scan, "scan_flow(flow, version, config)")
  Rel(agent, mcp, "applies agreed fixes with flow tools", "MCP")
```

---

## 10. Platform Compatibility

Pure Python with the standard library plus `packaging`; no file system, subprocess or OS-specific call. It runs wherever `lfx-mcp` runs: Linux, macOS, Windows, Docker, and the HTTP mount of the Langflow server.

| OS | Unit | E2E (real lfx-mcp) |
|---|---|---|
| macOS | `src/lfx/tests/unit/mcp/flow_scan/` | Run against a local server, 2026-12-17 |
| Linux, Windows | CI cross-platform matrix | Not run separately |
