"""Graph rules: what a model reads, sees and can send."""

from __future__ import annotations

from typing import Any

import pytest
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
    page_fetcher,
    tool_edge,
    vector_store,
    web_search,
)


def findings(flow_json: dict[str, Any], rule: str) -> list[dict[str, Any]]:
    return [finding for finding in scan_flow(flow_json)["findings"] if finding["rule"] == rule]


def research_agent(*, extra_tools: list[dict[str, Any]], **settings: Any) -> dict[str, Any]:
    """An agent that browses the web (untrusted) and searches company documents (private)."""
    owner, search, docs = agent(), web_search(), vector_store()
    nodes = [owner, search, docs, *extra_tools]
    edges = [tool_edge(search, owner), tool_edge(docs, owner), *[tool_edge(tool, owner) for tool in extra_tools]]
    return flow(nodes, edges, **settings)


def test_trifecta_is_high_on_a_private_flow_and_names_every_leg() -> None:
    [finding] = findings(research_agent(extra_tools=[gmail_send(name="Send Email")]), "lethal-trifecta")

    assert finding["severity"] == "high"
    assert "reads Web Search" in finding["evidence"]
    assert "can send through Send Email" in finding["evidence"]
    assert {component["name"] for component in finding["components"]} >= {"Agent", "Web Search", "Send Email"}


def test_trifecta_is_critical_when_outsiders_can_reach_the_flow() -> None:
    [finding] = findings(research_agent(extra_tools=[gmail_send()], access_type="PUBLIC"), "lethal-trifecta")

    assert finding["severity"] == "critical"


def test_removing_the_outbound_leg_clears_the_trifecta() -> None:
    assert findings(research_agent(extra_tools=[]), "lethal-trifecta") == []


def test_approval_on_every_outbound_action_breaks_the_trifecta() -> None:
    gated = gmail_send(tool_actions=[{"name": "send_email", "status": True, "approval_actions": ["approve", "reject"]}])

    assert findings(research_agent(extra_tools=[gated]), "lethal-trifecta") == []


def test_one_outbound_action_without_approval_keeps_the_trifecta() -> None:
    mail = gmail_send(
        tool_actions=[
            {"name": "send_email", "status": True, "approval_actions": ["approve", "reject"]},
            {"name": "reply_email", "status": True, "approval_actions": []},
        ]
    )

    assert findings(research_agent(extra_tools=[mail]), "lethal-trifecta")


def test_approval_does_not_gate_an_agent_type_that_ignores_it() -> None:
    owner = node("ToolCallingAgent", class_name="ToolCallingAgentComponent", name="Tool Calling Agent")
    search, docs = web_search(), vector_store()
    gated = gmail_send(tool_actions=[{"name": "send_email", "status": True, "approval_actions": ["approve", "reject"]}])
    edges = [tool_edge(search, owner), tool_edge(docs, owner), tool_edge(gated, owner)]

    assert findings(flow([owner, search, docs, gated], edges), "lethal-trifecta")
    [finding] = findings(flow([owner, search, docs, gated], edges), "actions-without-approval")
    assert "does not pause for approval" in finding["evidence"]


def test_web_readers_from_bundles_complete_the_trifecta() -> None:
    owner, docs, mail = agent(), vector_store(), gmail_send()
    tavily = node("TavilySearchComponent", class_name="TavilySearchComponent", name="Tavily")

    flow_json = flow(
        [owner, tavily, docs, mail], [tool_edge(tavily, owner), tool_edge(docs, owner), tool_edge(mail, owner)]
    )

    assert findings(flow_json, "lethal-trifecta")


def test_an_embedding_pipeline_has_no_model_and_no_trifecta() -> None:
    page = node("URLComponent", class_name="URLComponent", name="URL")
    store = node(
        "ext:datastax:AstraDBVectorStoreComponent@official",
        class_name="AstraDBVectorStoreComponent",
        template={"embedding_model": {"_input_type": "ModelInput", "model_type": "embedding"}},
    )
    saver = node("SaveToFile", class_name="SaveToFileComponent")

    pipeline = flow([page, store, saver], [edge(page, store, "ingest_data"), edge(store, saver, "input")])

    assert findings(pipeline, "lethal-trifecta") == []


def test_the_owners_own_chat_message_is_not_untrusted_content() -> None:
    source, owner, docs, mail = chat_input(), agent(), vector_store(), gmail_send()
    private_flow = flow(
        [source, owner, docs, mail],
        [edge(source, owner, "input_value"), tool_edge(docs, owner), tool_edge(mail, owner)],
    )

    assert findings(private_flow, "lethal-trifecta") == []
    assert findings({**private_flow, "access_type": "PUBLIC"}, "lethal-trifecta")


def test_a_sub_agents_outbound_tool_completes_the_lead_agents_trifecta() -> None:
    lead, helper, search, docs, mail = agent(), agent(), web_search(), vector_store(), gmail_send()
    nested = flow(
        [lead, helper, search, docs, mail],
        [tool_edge(search, lead), tool_edge(docs, lead), tool_edge(helper, lead), tool_edge(mail, helper)],
    )

    assert findings(nested, "lethal-trifecta")


def test_a_trifecta_split_across_two_agents_is_found() -> None:
    reader, sender, search, docs, mail = agent(), agent(), web_search(), vector_store(), gmail_send()
    split = flow(
        [reader, sender, search, docs, mail],
        [
            tool_edge(search, reader),
            tool_edge(docs, reader),
            edge(reader, sender, "input_value"),
            tool_edge(mail, sender),
        ],
    )

    [finding] = findings(split, "lethal-trifecta")
    assert "can send through" in finding["evidence"]


def test_untrusted_content_upstream_and_an_api_call_downstream_also_count() -> None:
    page, model, docs, request = (
        node("URLComponent", class_name="URLComponent", name="URL"),
        node("LanguageModelComponent", class_name="LanguageModelComponent", name="Model"),
        vector_store(),
        node("APIRequest", class_name="APIRequestComponent", name="API Request"),
    )
    pipeline = flow(
        [page, model, docs, request],
        [edge(page, model, "input_value"), edge(docs, model, "system_message"), edge(model, request, "body")],
    )

    [finding] = findings(pipeline, "lethal-trifecta")
    assert "can send through API Request" in finding["evidence"]


def test_acting_tools_without_approval_are_listed_by_action() -> None:
    owner = agent()
    mail = gmail_send(
        tool_actions=[
            {"name": "send_email", "status": True, "approval_actions": []},
            {"name": "draft_email", "status": True, "approval_actions": ["approve", "reject"]},
            {"name": "delete_email", "status": False, "approval_actions": []},
        ]
    )

    [finding] = findings(flow([owner, mail], [tool_edge(mail, owner)]), "actions-without-approval")

    assert finding["evidence"] == "no approval on: send_email"
    assert finding["severity"] == "medium"


def test_approval_on_every_action_clears_the_finding() -> None:
    owner = agent()
    mail = gmail_send(tool_actions=[{"name": "send_email", "status": True, "approval_actions": ["approve"]}])

    assert findings(flow([owner, mail], [tool_edge(mail, owner)]), "actions-without-approval") == []


def test_actions_without_approval_are_high_when_the_agent_reads_untrusted_content() -> None:
    owner, search, mail = agent(), web_search(), gmail_send()

    [finding] = findings(
        flow([owner, search, mail], [tool_edge(search, owner), tool_edge(mail, owner)]), "actions-without-approval"
    )
    assert finding["severity"] == "high"


def test_a_sub_agents_tool_is_reported_once_by_the_agent_that_holds_it() -> None:
    lead, helper, mail = agent(), agent(), gmail_send()

    found = findings(
        flow([lead, helper, mail], [tool_edge(helper, lead), tool_edge(mail, helper)]), "actions-without-approval"
    )

    assert len(found) == 1
    assert found[0]["components"][0]["id"] == helper["id"]


def api_request(method: str, agent_fields: tuple[str, ...]) -> dict[str, Any]:
    template = {"method": field(method), "url_input": field("https://pokeapi.co/api/v2/")}
    template |= {name: field("", tool_mode=True) for name in agent_fields}
    return node("APIRequest", class_name="APIRequestComponent", name="API Request", template=template)


@pytest.mark.parametrize(
    ("method", "agent_fields", "flagged"),
    [("GET", ("url_input",), False), ("GET", ("url_input", "curl_input"), False), ("POST", ("url_input",), True)],
)
def test_an_api_request_tool_acts_only_when_the_agent_can_write_with_it(
    method: str, agent_fields: tuple[str, ...], *, flagged: bool
) -> None:
    owner, request = agent(), api_request(method, agent_fields)

    assert bool(findings(flow([owner, request], [tool_edge(request, owner)]), "actions-without-approval")) is flagged


def test_mcp_tools_count_as_actions_only_when_their_names_write() -> None:
    owner = agent()
    reads = node(
        "MCPTools", class_name="MCPToolsComponent", tool_actions=[{"name": "remix__schema_get", "status": True}]
    )
    writes = node("MCPTools", class_name="MCPToolsComponent", tool_actions=[{"name": "create_issue", "status": True}])

    assert findings(flow([owner, reads], [tool_edge(reads, owner)]), "actions-without-approval") == []
    [finding] = findings(flow([owner, writes], [tool_edge(writes, owner)]), "actions-without-approval")
    assert finding["evidence"].startswith("no approval on: create_issue")


def test_an_agent_whose_only_outside_content_is_its_own_acting_tool_is_medium() -> None:
    owner, request = agent(), api_request("POST", ("url_input",))

    [finding] = findings(flow([owner, request], [tool_edge(request, owner)]), "actions-without-approval")

    assert finding["severity"] == "medium"


def test_a_read_only_fetch_tool_needs_no_approval() -> None:
    owner, page = agent(), node("URLComponent", class_name="URLComponent", name="URL")

    assert findings(flow([owner, page], [tool_edge(page, owner)]), "actions-without-approval") == []


def test_model_output_wired_into_code_is_flagged() -> None:
    model = node("LanguageModelComponent", class_name="LanguageModelComponent", name="Model")
    repl = node("PythonREPLComponent", class_name="PythonREPLComponent", name="Python REPL")

    [finding] = findings(flow([model, repl], [edge(model, repl, "python_code")]), "model-output-runs")

    assert finding["field"] == "python_code"
    assert finding["severity"] == "high"


def test_model_output_into_a_harmless_field_is_not_flagged() -> None:
    model = node("LanguageModelComponent", class_name="LanguageModelComponent", name="Model")
    repl = node("PythonREPLComponent", class_name="PythonREPLComponent", name="Python REPL")

    assert findings(flow([model, repl], [edge(model, repl, "global_imports")]), "model-output-runs") == []


def test_model_text_sent_as_a_request_body_is_not_code() -> None:
    model = node("LanguageModelComponent", class_name="LanguageModelComponent", name="Model")
    request = node("APIRequest", class_name="APIRequestComponent", name="API Request")

    assert findings(flow([model, request], [edge(model, request, "body")]), "model-output-runs") == []


@pytest.mark.parametrize(("settings", "severity"), [({}, "low"), ({"access_type": "PUBLIC"}, "low")])
def test_an_owner_document_in_the_instructions_is_low_whoever_can_run_the_flow(
    settings: dict[str, Any], severity: str
) -> None:
    files, model = node("File", class_name="FileComponent", name="File"), agent()

    [finding] = findings(
        flow([files, model], [edge(files, model, "system_prompt")], **settings), "untrusted-text-in-instructions"
    )

    assert finding["severity"] == severity


def test_outside_text_in_the_system_prompt_is_flagged_only_when_outsiders_write_it() -> None:
    source, prompt, owner = chat_input(), node("Prompt", class_name="PromptComponent"), agent()
    wired = flow([source, prompt, owner], [edge(source, prompt, "topic"), edge(prompt, owner, "system_prompt")])

    assert findings(wired, "untrusted-text-in-instructions") == []
    [finding] = findings({**wired, "access_type": "PUBLIC"}, "untrusted-text-in-instructions")
    assert finding["field"] == "system_prompt"


def test_pages_the_owner_picked_are_only_info_when_indexed() -> None:
    page, store = node("URLComponent", class_name="URLComponent", name="URL"), vector_store()

    [finding] = findings(flow([page, store], [edge(page, store, "ingest_data")]), "untrusted-content-indexed")

    assert finding["severity"] == "info"


def test_pages_a_caller_picks_are_medium_when_indexed() -> None:
    source, page, store = chat_input(), node("URLComponent", class_name="URLComponent", name="URL"), vector_store()
    wired = [edge(source, page, "urls"), edge(page, store, "ingest_data")]

    [finding] = findings(flow([source, page, store], wired, access_type="PUBLIC"), "untrusted-content-indexed")

    assert finding["severity"] == "medium"


def test_search_results_are_medium_when_indexed() -> None:
    search, store = web_search(), vector_store()

    [finding] = findings(flow([search, store], [edge(search, store, "ingest_data")]), "untrusted-content-indexed")

    assert finding["severity"] == "medium"


def test_outside_content_into_a_component_that_is_not_a_knowledge_base_is_not_flagged() -> None:
    page = node("URLComponent", class_name="URLComponent", name="URL")
    table = node("DataFrameOperations", class_name="DataFrameOperationsComponent")

    assert findings(flow([page, table], [edge(page, table, "input_df")]), "untrusted-content-indexed") == []


def test_reviewed_files_indexed_into_a_knowledge_base_are_not_flagged() -> None:
    files, store = node("File", class_name="FileComponent", name="File"), vector_store()

    assert findings(flow([files, store], [edge(files, store, "ingest_data")]), "untrusted-content-indexed") == []


def test_a_large_agent_budget_is_low_severity() -> None:
    owner = agent(max_iterations=500)

    [finding] = findings(flow([owner]), "agent-limits")

    assert finding["severity"] == "low"
    assert "max_iterations 500" in finding["evidence"]
    assert findings(flow([agent()]), "agent-limits") == []


def test_a_plain_chatbot_has_no_graph_findings() -> None:
    source, owner, sink = chat_input(), agent(system_prompt="Be brief."), chat_output()
    chatbot = flow([source, owner, sink], [edge(source, owner, "input_value"), edge(owner, sink, "input_value")])

    assert scan_flow(chatbot)["findings"] == []


def test_langflows_web_search_can_carry_data_out() -> None:
    owner, fetcher, docs = agent(), page_fetcher(), vector_store()

    assert findings(
        flow([owner, fetcher, docs], [tool_edge(fetcher, owner), tool_edge(docs, owner)]), "lethal-trifecta"
    )


def test_a_human_input_step_before_the_send_breaks_the_trifecta() -> None:
    owner, search, docs, gate, mail = (
        agent(),
        web_search(),
        vector_store(),
        node("HumanInput", class_name="HumanInputComponent"),
        gmail_send(),
    )
    wired = [
        tool_edge(search, owner),
        tool_edge(docs, owner),
        edge(owner, gate, "input_value"),
        edge(gate, mail, "body"),
    ]

    assert findings(flow([owner, search, docs, gate, mail], wired), "lethal-trifecta") == []


def test_approval_is_not_enforced_while_the_structured_output_is_used() -> None:
    owner, search, docs, sink = agent(), web_search(), vector_store(), chat_output()
    gated = gmail_send(tool_actions=[{"name": "send_email", "status": True, "approval_actions": ["approve", "reject"]}])
    wired = [
        tool_edge(search, owner),
        tool_edge(docs, owner),
        tool_edge(gated, owner),
        edge(owner, sink, "input_value", output="structured_response"),
    ]

    assert findings(flow([owner, search, docs, gated, sink], wired), "lethal-trifecta")


def test_two_models_sharing_what_they_read_give_one_trifecta() -> None:
    first, second, search, docs = agent(), agent(), web_search(), vector_store()
    mail_one, mail_two = gmail_send(name="Send A"), gmail_send(name="Send B")
    wired = [
        tool_edge(search, first),
        tool_edge(docs, first),
        tool_edge(mail_one, first),
        edge(first, second, "input_value"),
        tool_edge(mail_two, second),
    ]

    [finding] = findings(flow([first, second, search, docs, mail_one, mail_two], wired), "lethal-trifecta")

    assert "Send A" in finding["evidence"]
    assert "Send B" in finding["evidence"]


def test_a_trigger_is_outside_content_but_not_private_data() -> None:
    trigger = node("ext:slack:SlackOnMessageTriggerComponent@official", class_name="SlackOnMessageTriggerComponent")
    owner, reply = agent(), node("ext:slack:SlackPostAsAppComponent@official", class_name="SlackPostAsAppComponent")

    bot = flow([trigger, owner, reply], [edge(trigger, owner, "input_value"), tool_edge(reply, owner)])

    assert findings(bot, "lethal-trifecta") == []
