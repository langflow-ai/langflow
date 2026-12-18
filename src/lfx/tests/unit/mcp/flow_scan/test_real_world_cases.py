"""Cases taken from real flows and from independent reviews: the scan must report them, or must stay quiet."""

from __future__ import annotations

import json
from typing import Any

import pytest
from lfx.mcp.flow_scan.component_roles import CODE, LLM, MCP, OUTBOUND, SQL, UNTRUSTED, roles_for
from lfx.mcp.flow_scan.flow_graph import FlowGraph
from lfx.mcp.flow_scan.scanner import MAX_PROMPTS, scan_flow
from lfx.mcp.server import client_scope

from tests.unit.mcp.fake_langflow import FakeLangflow
from tests.unit.mcp.flow_scan.flows import (
    FLOW_ID,
    agent,
    chat_input,
    edge,
    field,
    flow,
    gmail_send,
    node,
    note,
    tool_edge,
    vector_store,
    web_search,
)


def findings(flow_json: dict[str, Any], rule: str, **scan: Any) -> list[dict[str, Any]]:
    return [finding for finding in scan_flow(flow_json, **scan)["findings"] if finding["rule"] == rule]


def webhook_node() -> dict[str, Any]:
    return node("Webhook", class_name="WebhookComponent", name="Webhook")


@pytest.mark.parametrize(
    ("target", "field_name", "settings", "severity"),
    [
        (node("APIRequest", class_name="APIRequestComponent"), "url_input", {"webhook": True}, "low"),
        (
            node(
                "APIRequest",
                class_name="APIRequestComponent",
                template={"headers": field([{"key": "Authorization", "value": "Bearer {TOKEN}"}])},
            ),
            "url_input",
            {"webhook": True},
            "high",
        ),
        (
            node("APIRequest", class_name="APIRequestComponent", template={"method": field("POST")}),
            "url_input",
            {"webhook": True},
            "high",
        ),
        (node("SQLComponent", class_name="SQLComponent"), "query", {"access_type": "PUBLIC"}, "critical"),
        (gmail_send(), "to", {"webhook": True}, "medium"),
        (node("URLComponent", class_name="URLComponent"), "urls", {"access_type": "PUBLIC"}, "low"),
    ],
)
def test_outside_text_into_a_query_an_address_or_a_recipient_is_reported(
    target: dict[str, Any], field_name: str, settings: dict[str, Any], severity: str
) -> None:
    source = webhook_node() if settings.get("webhook") else chat_input()

    [finding] = findings(flow([source, target], [edge(source, target, field_name)], **settings), "outside-input-runs")

    assert finding["severity"] == severity


def test_a_webhook_payload_into_code_is_reported_by_the_code_rule_only() -> None:
    source, repl = webhook_node(), node("PythonREPLComponent", class_name="PythonREPLComponent")
    hooked = flow([source, repl], [edge(source, repl, "python_code")], webhook=True)

    [finding] = findings(hooked, "code-runs-on-server")

    assert finding["severity"] == "critical"
    assert findings(hooked, "outside-input-runs") == []


@pytest.mark.parametrize(("version", "severity"), [("1.10.1", "high"), ("1.10.0", "critical")])
def test_visitors_with_a_link_cannot_reach_code_from_1_10_1(version: str, severity: str) -> None:
    source, repl = chat_input(), node("PythonREPLComponent", class_name="PythonREPLComponent")
    public = flow([source, repl], [edge(source, repl, "python_code")], access_type="PUBLIC")

    [finding] = findings(public, "code-runs-on-server", version=version)

    assert finding["severity"] == severity


@pytest.mark.parametrize(("version", "reported"), [("1.13.3", False), ("1.13.2", True)])
def test_visitors_cannot_pick_a_request_address_from_1_13_3(version: str, *, reported: bool) -> None:
    source, request = chat_input(), node("APIRequest", class_name="APIRequestComponent")
    public = flow([source, request], [edge(source, request, "url_input")], access_type="PUBLIC")

    assert bool(findings(public, "outside-input-runs", version=version)) is reported


def test_a_model_picking_an_address_matters_only_with_private_data() -> None:
    model, page = (
        node("LanguageModel", class_name="LanguageModelComponent"),
        node("URLComponent", class_name="URLComponent"),
    )
    docs = vector_store()

    assert findings(flow([model, page], [edge(model, page, "urls")]), "model-output-runs") == []
    with_docs = flow([docs, model, page], [edge(docs, model, "system_message"), edge(model, page, "urls")])
    assert findings(with_docs, "model-output-runs")


def test_an_openapi_agent_with_dangerous_requests_is_a_way_out_by_itself() -> None:
    openapi = node(
        "OpenAPIAgent", class_name="OpenAPIAgentComponent", template={"allow_dangerous_requests": field(value=True)}
    )
    search, docs = web_search(), vector_store()
    wired = [tool_edge(search, openapi), tool_edge(docs, openapi)]

    assert findings(flow([openapi, search, docs], wired), "agent-sends-any-request")
    assert findings(flow([openapi, search, docs], wired), "lethal-trifecta")


def test_a_csv_agent_without_the_setting_runs_no_code() -> None:
    csv_agent = node("CSVAgent", class_name="CSVAgentComponent")

    graph = FlowGraph(flow([csv_agent]))

    assert CODE not in graph.nodes[csv_agent["id"]].roles
    assert findings(flow([csv_agent]), "model-writes-code") == []


def test_grouped_reader_and_sender_used_by_an_outside_agent_form_a_trifecta() -> None:
    reader = node("ext:google:GmailLoaderComponent@official", class_name="GmailLoaderComponent", name="Inbox")
    sender = gmail_send(name="Send")
    group = node("GroupNode", class_name="GroupNode", name="Mail group")
    group["data"]["node"]["flow"] = {"data": {"nodes": [reader, sender], "edges": []}}
    group["data"]["node"]["outputs"] = [
        {"name": "out_reader", "proxy": {"id": reader["id"], "name": "component_as_tool"}}
    ]
    owner, docs = agent(), vector_store()
    into_agent = edge(group, owner, "tools", output="out_reader")
    send_edge = {
        "source": sender["id"],
        "target": owner["id"],
        "data": {"sourceHandle": {"name": "component_as_tool"}, "targetHandle": {"fieldName": "tools"}},
    }

    grouped = flow([group, owner, docs], [into_agent, send_edge, tool_edge(docs, owner)])

    assert findings(grouped, "lethal-trifecta")
    assert FlowGraph(grouped).nodes[group["id"]].roles == frozenset()


def test_a_proxy_edge_into_a_group_reaches_the_inner_component() -> None:
    source, repl = webhook_node(), node("PythonREPLComponent", class_name="PythonREPLComponent")
    group = node("GroupNode", class_name="GroupNode")
    group["data"]["node"]["flow"] = {"data": {"nodes": [repl], "edges": []}}
    into_group = {
        "source": source["id"],
        "target": group["id"],
        "data": {"targetHandle": {"fieldName": "python_code_x", "proxy": {"id": repl["id"], "field": "python_code"}}},
    }

    [finding] = findings(flow([source, group], [into_group], webhook=True), "code-runs-on-server")

    assert finding["severity"] == "critical"


def test_a_key_pasted_into_a_canvas_note_is_found() -> None:
    key = "sk-" + "proj-" + ("Ab3" * 12)

    [finding] = findings(flow([note(f"remember: {key}")]), "secret-in-text")

    assert finding["components"][0]["name"] == "Note"
    assert key not in json.dumps(scan_flow(flow([note(f"remember: {key}")])))


def test_recipient_fields_are_configuration_not_personal_data() -> None:
    mail = gmail_send(template={"to": field("joana.lima@empresa.com.br")})

    assert findings(flow([mail]), "personal-data-in-flow") == []


def test_a_table_of_customers_is_medium() -> None:
    rows = node(
        "CreateList",
        class_name="CreateListComponent",
        template={"rows": field([{"email": f"cliente{index}@gmail.com"} for index in range(12)])},
    )

    [finding] = findings(flow([rows]), "personal-data-in-flow")

    assert finding["severity"] == "medium"
    assert finding["evidence"].startswith("12 email address")


@pytest.mark.parametrize(
    ("value", "severity"),
    [("postgresql://app:" + "Pw12345678@db:5432/app", "critical"), ("sqlite:///./langflow.db", None)],
)
def test_a_database_url_holds_a_key_only_when_it_has_a_password(value: str, severity: str | None) -> None:
    sql = node("SQLComponent", class_name="SQLComponent", template={"database_url": field(value)})

    found = findings(flow([sql]), "secret-stored-in-flow")

    assert [f["severity"] for f in found] == ([severity] if severity else [])


def test_an_aws_key_in_a_secret_field_is_not_mistaken_for_a_variable_name() -> None:
    key = "AK" + "IA" + "Q" * 16
    store = node(
        "S3", class_name="S3Component", template={"aws_access_key": field(key, password=True, load_from_db=False)}
    )

    assert findings(flow([store]), "secret-stored-in-flow")


def test_a_field_that_names_a_secret_is_not_a_key() -> None:
    secrets = node(
        "SecretsManager",
        class_name="SecretsManagerComponent",
        template={"secret_name": field("prod-db-credential-2024")},
    )

    assert findings(flow([secrets]), "secret-stored-in-flow") == []


@pytest.mark.parametrize(
    ("url", "severity"),
    [("https://admin:" + "Pw123456@h.org/x", "critical"), ("https://h.org/x?to" + "ken=" + "abc123def456", "high")],
)
def test_credentials_in_urls_are_rated_by_kind(url: str, severity: str) -> None:
    request = node("APIRequest", class_name="APIRequestComponent", template={"url_input": field(url)})

    [finding] = findings(flow([request]), "credential-in-url")

    assert finding["severity"] == severity


def test_old_smart_transform_code_with_full_builtins_is_critical() -> None:
    old = node(
        "Smart Transform",
        class_name="LambdaFilterComponent",
        template={"code": field("result = eval(lambda_text)(data)")},
    )

    [finding] = findings(flow([old]), "model-writes-code", version="1.15.0")

    assert finding["severity"] == "critical"


def test_a_prompt_holding_a_credential_is_withheld_from_the_report() -> None:
    pem = "-----BEGIN " + "PRIVATE" + " KEY-----\nMIIE" + "x" * 100 + "\n-----END " + "PRIVATE" + " KEY-----"
    owner = agent(system_prompt=f"Sign with {pem}")

    [entry] = scan_flow(flow([owner]))["prompts_to_review"]

    assert entry["excerpt"].startswith("[withheld")
    assert "MIIE" not in json.dumps(scan_flow(flow([owner])))


def test_prompts_beyond_the_cap_are_counted() -> None:
    prompts = [node("Prompt", class_name="PromptComponent", template={"template": field(f"P{i}")}) for i in range(15)]

    report = scan_flow(flow(prompts))

    assert report["omitted_prompts"] == 15 - MAX_PROMPTS


def test_a_lone_surrogate_in_a_name_does_not_break_the_report() -> None:
    owner = agent()
    owner["data"]["node"]["display_name"] = "Agent \ud800"
    repl = node("PythonREPLComponent", class_name="PythonREPLComponent")

    report = scan_flow(flow([owner, repl], [tool_edge(repl, owner)]))

    assert json.dumps(report).encode("utf-8")


def test_an_unlimited_budget_is_reported() -> None:
    [finding] = findings(flow([agent(max_iterations=float("inf"))]), "agent-limits")

    assert finding["evidence"] == "max_iterations unlimited"


def test_a_tool_wired_twice_counts_once() -> None:
    owner, mail = agent(), gmail_send()

    graph = FlowGraph(flow([owner, mail], [tool_edge(mail, owner), tool_edge(mail, owner)]))

    assert len(graph.tools_of(owner["id"])) == 1


@pytest.mark.parametrize(
    ("class_name", "type_name", "expected"),
    [
        ("MCPStdio", "MCPStdio", {MCP, OUTBOUND}),
        ("WatsonxDataPrestoComponent", "WatsonxDataPrestoComponent", {SQL}),
        ("DoclingInlineComponent", "DoclingInlineComponent", {UNTRUSTED}),
    ],
)
def test_components_missed_before_get_their_roles(class_name: str, type_name: str, expected: set[str]) -> None:
    assert expected <= roles_for(class_name, type_name)


def test_storing_messages_is_not_reading_history() -> None:
    assert roles_for("StoreMessageComponent", "StoreMessage") == frozenset()


def test_a_vendor_model_without_model_in_its_name_is_found_by_its_output() -> None:
    model = node("WatsonxAIComponent", class_name="WatsonxAIComponent")
    model["data"]["node"]["outputs"] = [{"name": "model_output", "types": ["LanguageModel"]}]

    assert LLM in FlowGraph(flow([model])).nodes[model["id"]].roles


async def test_the_tool_reads_the_projects_mcp_authentication() -> None:
    from lfx.mcp.tools.flow_security import scan_flow_security

    fake = FakeLangflow()
    exposed = {**flow([agent()], mcp_enabled=True), "folder_id": "project-1"}
    fake.on("GET", f"/flows/{FLOW_ID}", exposed)
    fake.on("GET", "/mcp/project/project-1", {"auth_settings": {"auth_type": "none"}, "tools": []})

    async with client_scope(fake):
        report = await scan_flow_security(FLOW_ID)

    assert report["flow"]["exposure"] == ["MCP tool"]


@pytest.mark.parametrize(
    ("type_name", "class_name"),
    [
        ("UnifiedWebSearch", "WebSearchComponent"),
        ("AgentQL", "AgentQL"),
        ("ApifyActors", "ApifyActorsComponent"),
        ("ScrapeGraphSearchApi", "ScrapeGraphSearchApi"),
    ],
)
def test_searching_or_fetching_pages_is_not_an_action_to_approve(type_name: str, class_name: str) -> None:
    owner, fetcher = agent(), node(type_name, class_name=class_name)

    assert findings(flow([owner, fetcher], [tool_edge(fetcher, owner)]), "actions-without-approval") == []
