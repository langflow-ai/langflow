"""Runs started without a key: what visitors can reach, what Langflow refuses them, and who counts as outside."""

from __future__ import annotations

from typing import Any

import pytest
from lfx.mcp.flow_scan.credentials import needs_owner
from lfx.mcp.flow_scan.flow_graph import FlowGraph
from lfx.mcp.flow_scan.scanner import scan_flow

from tests.unit.mcp.flow_scan.flows import (
    agent,
    chat_input,
    chat_output,
    edge,
    field,
    flow,
    gmail_send,
    node,
    tool_edge,
)


def findings(flow_json: dict[str, Any], rule: str, **scan: Any) -> list[dict[str, Any]]:
    return [finding for finding in scan_flow(flow_json, **scan)["findings"] if finding["rule"] == rule]


def knowledge() -> dict[str, Any]:
    return node("KnowledgeBase", class_name="KnowledgeBaseComponent", name="Knowledge Base")


def chroma() -> dict[str, Any]:
    return node("Chroma", class_name="ChromaVectorStoreComponent", name="Chroma")


def webhook() -> dict[str, Any]:
    return node("Webhook", class_name="WebhookComponent", name="Webhook")


def mail_agent(**settings: Any) -> dict[str, Any]:
    source, owner, base, mail = chat_input(), agent(), knowledge(), gmail_send(name="Send")
    wired = [edge(source, owner, "input_value"), tool_edge(base, owner), tool_edge(mail, owner)]
    return flow([source, owner, base, mail], wired, **settings)


@pytest.mark.parametrize(("version", "severity"), [("1.11.0", "critical"), ("1.12.0", None), ("1.15.0", None)])
def test_visitors_cannot_use_the_owners_mail_or_knowledge_from_1_12(version: str, severity: str | None) -> None:
    found = findings(mail_agent(access_type="PUBLIC"), "lethal-trifecta", version=version)

    assert [finding["severity"] for finding in found] == ([severity] if severity else [])


def test_an_open_mcp_project_gets_the_same_stand_in_user() -> None:
    exposed = mail_agent(mcp_enabled=True)

    assert findings(exposed, "lethal-trifecta", version="1.15.0", project_auth="none") == []
    assert findings(exposed, "lethal-trifecta", version="1.11.0", project_auth="none")


def test_a_flow_langflow_refuses_to_visitors_is_scored_on_keyed_runs_only() -> None:
    source, owner = chat_input(), agent()
    runner = node("RunFlow", class_name="RunFlowComponent", name="Run Flow")
    public = flow(
        [source, owner, runner], [edge(source, owner, "input_value"), tool_edge(runner, owner)], access_type="PUBLIC"
    )

    report = scan_flow(public, version="1.15.0")

    rules = {finding["rule"] for finding in report["findings"]}
    assert not rules & {"public-flow", "no-guardrail"}
    assert any(
        "refuses to run this flow" in limit and "Run Flow calls another flow" in limit for limit in report["limits"]
    )
    assert "public-flow" in {finding["rule"] for finding in scan_flow(public, version="1.10.0")["findings"]}


def test_a_webhook_does_not_make_the_chat_input_attacker_text() -> None:
    hook = webhook()
    text = node("TextInput", class_name="TextInputComponent", name="Text Input", template={"input_value": field("x")})
    request = node("APIRequest", class_name="APIRequestComponent")
    hooked = flow([hook, text, request], [edge(text, request, "url_input")], webhook=True)

    assert findings(hooked, "outside-input-runs") == []
    assert findings(flow([hook, request], [edge(hook, request, "url_input")], webhook=True), "outside-input-runs")


def test_pages_the_owner_chose_stay_info_when_indexed_on_a_public_flow() -> None:
    page = node("URLComponent", class_name="URLComponent", name="URL")
    base = node("KnowledgeIngestion", class_name="KnowledgeIngestionComponent")

    [finding] = findings(
        flow([page, base], [edge(page, base, "input_df")], access_type="PUBLIC"), "untrusted-content-indexed"
    )

    assert finding["severity"] == "info"


@pytest.mark.parametrize(("version", "severity"), [("1.15.0", "medium"), ("1.11.0", "high")])
def test_a_required_credential_left_empty_still_keeps_visitors_out(version: str, severity: str) -> None:
    source = chat_input()
    sql = node("SQLAgent", class_name="SQLAgentComponent", template={"database_url": field("", required=True)})
    public = flow([source, sql], [edge(source, sql, "input_value")], access_type="PUBLIC")

    [finding] = findings(public, "model-writes-sql", version=version)

    assert finding["severity"] == severity


def test_visitors_get_private_data_only_from_stores_that_need_no_credential() -> None:
    source, owner = chat_input(), agent()
    astra = node(
        "AstraDB", class_name="AstraDBVectorStoreComponent", template={"token": field("", required=True, password=True)}
    )

    def public(store: dict[str, Any]) -> dict[str, Any]:
        wired = [edge(source, owner, "input_value"), tool_edge(store, owner)]
        return flow([source, owner, store], wired, access_type="PUBLIC")

    assert findings(public(chroma()), "private-data-to-visitors", version="1.15.0")
    assert findings(public(astra), "private-data-to-visitors", version="1.15.0") == []
    assert findings(public(astra), "private-data-to-visitors", version="1.11.0")


def test_a_visitors_own_text_in_the_instructions_is_low_when_the_model_sees_nothing_private() -> None:
    source, owner, store = chat_input(), agent(), chroma()

    [alone] = findings(
        flow([source, owner], [edge(source, owner, "system_prompt")], access_type="PUBLIC"),
        "untrusted-text-in-instructions",
    )
    with_docs = flow(
        [source, owner, store], [edge(source, owner, "system_prompt"), tool_edge(store, owner)], access_type="PUBLIC"
    )
    [docs] = findings(with_docs, "untrusted-text-in-instructions")

    assert alone["severity"] == "low"
    assert docs["severity"] == "medium"


def test_approval_on_agent_code_saved_before_tool_approval_is_not_trusted() -> None:
    approved = [{"name": "send_email", "status": True, "approval_actions": ["approve", "reject"]}]
    old, current = (
        agent(code="class AgentComponent(LCToolsAgentComponent):\n    pass\n"),
        agent(code="ToolApprovalMixin"),
    )
    mail = gmail_send(tool_actions=approved)

    [finding] = findings(flow([old, mail], [tool_edge(mail, old)]), "actions-without-approval")

    assert "does not pause for approval" in finding["evidence"]
    restricted = {"allow_custom_components": False}
    assert findings(flow([old, mail], [tool_edge(mail, old)]), "actions-without-approval", config=restricted) == []
    assert findings(flow([current, mail], [tool_edge(mail, current)]), "actions-without-approval") == []


def test_shared_memory_needs_messages_that_langflow_keeps() -> None:
    hook, owner, out = webhook(), agent(), chat_output()
    slack = node("ext:slack:SlackSendMessage@official", class_name="SlackSendMessageComponent")

    no_store = flow([hook, owner, slack], [edge(hook, owner, "input_value"), tool_edge(slack, owner)], webhook=True)
    kept_edges = [edge(hook, owner, "input_value"), edge(owner, out, "input_value"), tool_edge(slack, owner)]
    kept = flow([hook, owner, out, slack], kept_edges, webhook=True)

    assert findings(no_store, "shared-conversation-memory") == []
    assert findings(kept, "shared-conversation-memory")


def test_a_fixed_mem0_user_shares_memories_between_mcp_callers() -> None:
    memory = node("Mem0", class_name="Mem0MemoryComponent", name="Mem0", template={"user_id": field("support-bot")})
    source, owner = chat_input(), agent()
    wired = [edge(source, owner, "input_value"), edge(memory, owner, "memory")]
    exposed = flow([memory, source, owner], wired, mcp_enabled=True)

    [finding] = findings(exposed, "shared-conversation-memory", project_auth="none")

    assert finding["severity"] == "high"
    assert finding["evidence"].startswith("session ID fixed")


def test_a_model_runs_for_visitors_on_the_servers_own_provider_keys() -> None:
    template = {"api_key": field("", required=True, password=True)}
    model = node("LanguageModel", class_name="LanguageModelComponent", template=template)

    assert needs_owner(FlowGraph(flow([model])).nodes[model["id"]]) is False


def test_visitors_cannot_send_mail_as_the_owner_even_when_the_template_shows_no_credential() -> None:
    source, owner, store, mail = chat_input(), agent(), chroma(), gmail_send(name="Send")
    wired = [edge(source, owner, "input_value"), tool_edge(store, owner), tool_edge(mail, owner)]
    public = flow([source, owner, store, mail], wired, access_type="PUBLIC")

    assert findings(public, "lethal-trifecta", version="1.15.0") == []
    assert findings(public, "private-data-to-visitors", version="1.15.0")


def test_the_message_history_component_reads_nothing_when_no_message_is_kept() -> None:
    hook, history, owner, out = (
        webhook(),
        node("Memory", class_name="MemoryComponent"),
        agent(n_messages=0),
        chat_output(),
    )
    slack = node("ext:slack:SlackSendMessage@official", class_name="SlackSendMessageComponent")
    wired = [edge(hook, owner, "input_value"), edge(history, owner, "memory"), tool_edge(slack, owner)]

    assert findings(flow([hook, history, owner, slack], wired, webhook=True), "shared-conversation-memory") == []
    kept = flow([hook, history, owner, slack, out], [*wired, edge(owner, out, "input_value")], webhook=True)
    assert findings(kept, "shared-conversation-memory")


def test_a_public_flow_with_harmless_tools_is_low_and_with_a_fetcher_medium() -> None:
    source, owner = chat_input(), agent()
    calculator = node("Calculator", class_name="CalculatorComponent", name="Calculator")
    page = node("URLComponent", class_name="URLComponent", name="URL")

    def public(tool: dict[str, Any]) -> dict[str, Any]:
        wired = [edge(source, owner, "input_value"), tool_edge(tool, owner)]
        return flow([source, owner, tool], wired, access_type="PUBLIC")

    [harmless] = findings(public(calculator), "public-flow")
    [fetching] = findings(public(page), "public-flow")

    assert harmless["severity"] == "low"
    assert fetching["severity"] == "medium"
    assert "visitors can use URL" in fetching["evidence"]
