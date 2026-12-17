"""Flow shapes that change what reaches what: Run Flow, loops, ToolGuard, Human Input, A2A, MCP, memories."""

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
    web_search,
)

CHILD = "11111111-2222-3333-4444-555555555555"


def findings(flow_json: dict[str, Any], rule: str, **scan: Any) -> list[dict[str, Any]]:
    return [finding for finding in scan_flow(flow_json, **scan)["findings"] if finding["rule"] == rule]


def limits(flow_json: dict[str, Any], **scan: Any) -> list[str]:
    return scan_flow(flow_json, **scan)["limits"]


def webhook() -> dict[str, Any]:
    return node("Webhook", class_name="WebhookComponent", name="Webhook")


def slack() -> dict[str, Any]:
    return node("ext:slack:SlackSendMessage@official", class_name="SlackSendMessageComponent", name="Slack")


def gmail_reader() -> dict[str, Any]:
    return node("ext:google:GmailLoaderComponent@official", class_name="GmailLoaderComponent", name="Inbox")


def knowledge() -> dict[str, Any]:
    return node("KnowledgeBase", class_name="KnowledgeBaseComponent", name="Knowledge Base")


def run_flow(child: str = CHILD) -> dict[str, Any]:
    return node("RunFlow", class_name="RunFlowComponent", name="Run Flow", template={"flow_id_selected": field(child)})


def chat_only_flow() -> dict[str, Any]:
    source, model, out = chat_input(), node("LanguageModel", class_name="LanguageModelComponent"), chat_output()
    return flow([source, model, out], [edge(source, model, "input_value"), edge(model, out, "input_value")])


def test_a_run_flow_whose_flow_only_chats_is_no_way_out() -> None:
    owner, inbox, runner = agent(), gmail_reader(), run_flow()
    wired = flow([owner, inbox, runner], [tool_edge(inbox, owner), tool_edge(runner, owner)])

    assert findings(wired, "lethal-trifecta", called_flows={CHILD: chat_only_flow()}) == []
    assert findings(wired, "actions-without-approval", called_flows={CHILD: chat_only_flow()}) == []


def test_a_run_flow_reached_by_a_webhook_carries_its_flows_model_and_tools() -> None:
    child_agent, child_inbox, child_send, child_input = agent(), gmail_reader(), gmail_send(), chat_input()
    child = flow(
        [child_input, child_agent, child_inbox, child_send],
        [
            edge(child_input, child_agent, "input_value"),
            tool_edge(child_inbox, child_agent),
            tool_edge(child_send, child_agent),
        ],
    )
    hook, runner = webhook(), run_flow()
    parent = flow([hook, runner], [edge(hook, runner, "input_value")], webhook=True)

    [finding] = findings(parent, "lethal-trifecta", called_flows={CHILD: child})

    assert finding["severity"] == "critical"


def test_a_flow_run_as_a_tool_adds_untrusted_text_only_from_what_it_reads() -> None:
    owner, base, send, runner = agent(), knowledge(), slack(), run_flow()
    wired = flow(
        [owner, base, send, runner], [tool_edge(base, owner), tool_edge(send, owner), tool_edge(runner, owner)]
    )

    assert findings(wired, "lethal-trifecta", called_flows={CHILD: chat_only_flow()}) == []
    inbox, result = gmail_reader(), chat_output()
    assert findings(
        wired, "lethal-trifecta", called_flows={CHILD: flow([inbox, result], [edge(inbox, result, "input_value")])}
    )
    assert findings(wired, "lethal-trifecta", called_flows={CHILD: flow([gmail_reader()])}) == []


def test_code_in_a_flow_run_as_a_tool_is_a_way_out_and_acting_in_it_is_an_action() -> None:
    owner, search, base, runner = agent(), web_search(), knowledge(), run_flow()
    wired = flow(
        [owner, search, base, runner], [tool_edge(search, owner), tool_edge(base, owner), tool_edge(runner, owner)]
    )
    source, custom = chat_input(), node("CustomComponent", class_name="CustomComponent")
    coded = flow([source, custom], [edge(source, custom, "input_value")])
    switch = node("ext:homeassistant:HomeAssistantControl@official", class_name="HomeAssistantControl")
    control = flow([source, switch], [edge(source, switch, "input_value")])

    restricted = {"allow_custom_components": False}

    assert findings(wired, "lethal-trifecta", called_flows={CHILD: coded})
    assert findings(wired, "lethal-trifecta", called_flows={CHILD: coded}, config=restricted) == []
    assert findings(wired, "actions-without-approval", called_flows={CHILD: control})


def test_toolguard_judges_the_tools_it_wraps_and_adds_no_way_out_itself() -> None:
    owner, inbox, send = agent(), gmail_reader(), gmail_send(name="Send")
    policies = node("Policies", class_name="PoliciesComponent", name="Policies")
    reader_only = flow([owner, inbox, policies], [edge(inbox, policies, "in_tools"), tool_edge(policies, owner)])
    with_send = flow(
        [owner, inbox, send, policies],
        [edge(inbox, policies, "in_tools"), edge(send, policies, "in_tools"), tool_edge(policies, owner)],
    )

    assert findings(reader_only, "lethal-trifecta") == []
    assert findings(reader_only, "actions-without-approval") == []
    [action] = findings(with_send, "actions-without-approval")
    assert "Send" in action["evidence"]


def test_what_a_loop_body_hands_back_reaches_only_the_finished_list() -> None:
    loop = node("Loop", class_name="LoopComponent", name="Loop")
    headers = {"headers": field([{"key": "Authorization", "value": "Bearer {TOKEN}"}])}
    request = node("APIRequest", class_name="APIRequestComponent", name="API Request", template=headers)
    model, out = node("LanguageModel", class_name="LanguageModelComponent"), chat_output()
    feedback = {
        "source": model["id"],
        "target": loop["id"],
        "data": {"sourceHandle": {"name": "text_output"}, "targetHandle": {"name": "item", "type": "other"}},
    }
    wired = [edge(loop, request, "url_input", output="item"), edge(request, model, "input_value"), feedback]
    wired.append(edge(loop, out, "input_value", output="done"))

    assert findings(flow([loop, request, model, out], wired), "model-output-runs") == []


@pytest.mark.parametrize("between", [False, True])
def test_a_human_input_step_stops_outside_text_from_reaching_a_query(*, between: bool) -> None:
    source, gate, sql = (
        chat_input(),
        node("HumanInput", class_name="HumanInputComponent"),
        node("SQLComponent", class_name="SQLComponent"),
    )
    prompt = node("Prompt", class_name="PromptComponent")
    nodes, wired = [source, gate, sql], [edge(source, gate, "input_value")]
    if between:
        nodes.append(prompt)
        wired += [edge(gate, prompt, "template"), edge(prompt, sql, "query")]
    else:
        wired.append(edge(gate, sql, "query"))

    assert findings(flow(nodes, wired, access_type="PUBLIC"), "outside-input-runs", version="1.9.0") == []


def test_a_webhook_langflow_refuses_drives_no_finding() -> None:
    hook, owner, store, send = webhook(), agent(), node("Chroma", class_name="ChromaVectorStoreComponent"), gmail_send()
    gate, out = node("HumanInput", class_name="HumanInputComponent"), chat_output()
    wired = [edge(hook, owner, "input_value"), tool_edge(store, owner), tool_edge(send, owner)]
    wired += [edge(owner, gate, "input_value"), edge(gate, out, "input_value")]

    found = findings(
        flow([hook, owner, store, send, gate, out], wired, webhook=True), "lethal-trifecta", version="1.15.0"
    )

    assert all(finding["severity"] != "critical" for finding in found)


def a2a_mail_agent(*, approved: bool) -> dict[str, Any]:
    rows = [{"name": "send_email", "status": True, "approval_actions": ["approve", "reject"] if approved else []}]
    source, owner, inbox, send = chat_input(), agent(), gmail_reader(), gmail_send(tool_actions=rows)
    wired = [edge(source, owner, "input_value"), tool_edge(inbox, owner), tool_edge(send, owner)]
    return flow([source, owner, inbox, send], wired, a2a_enabled=True)


def test_an_a2a_caller_answers_its_own_approvals() -> None:
    on = {"a2a_enabled": True}

    [finding] = findings(
        a2a_mail_agent(approved=True), "lethal-trifecta", version="1.11.4", project_auth="unset", config=on
    )
    [action] = findings(
        a2a_mail_agent(approved=True), "actions-without-approval", version="1.11.4", project_auth="unset", config=on
    )

    assert finding["severity"] == "critical"
    assert "send_email" in action["evidence"]
    assert "A2A callers answer any approval themselves" in action["evidence"]
    assert "need a key" in action["fix"]
    assert findings(a2a_mail_agent(approved=True), "lethal-trifecta", version="1.11.4") == []


def test_an_a2a_caller_also_answers_a_human_input_step_before_a_send() -> None:
    source, owner, gate, send = (
        chat_input(),
        agent(),
        node("HumanInput", class_name="HumanInputComponent"),
        gmail_send(),
    )
    store = node("Chroma", class_name="ChromaVectorStoreComponent", name="Chroma")
    wired = [edge(source, owner, "input_value"), tool_edge(store, owner), edge(owner, gate, "input_value")]
    a2a = flow([source, owner, store, gate, send], [*wired, edge(gate, send, "body")], a2a_enabled=True)

    [finding] = findings(a2a, "lethal-trifecta", version="1.11.4", project_auth="unset", config={"a2a_enabled": True})

    assert finding["severity"] == "critical"
    assert findings(a2a, "lethal-trifecta", version="1.11.4") == []


def test_a_tools_data_output_does_not_fire_when_an_agent_calls_it() -> None:
    owner, search, base, helper, send = (
        agent(),
        web_search(),
        knowledge(),
        node("Prompt", class_name="PromptComponent"),
        slack(),
    )
    wired = [tool_edge(search, owner), tool_edge(base, owner), tool_edge(helper, owner), edge(helper, send, "message")]

    assert findings(flow([owner, search, base, helper, send], wired), "lethal-trifecta") == []


def test_notify_and_listen_meet_only_on_the_same_key() -> None:
    hook, sql = webhook(), node("SQLComponent", class_name="SQLComponent")
    notify = node("Notify", class_name="NotifyComponent", template={"context_key": field("orders")})
    listen = node("Listen", class_name="ListenComponent", template={"context_key": field("refunds")})
    wired = [edge(hook, notify, "input_value"), edge(listen, sql, "query")]

    assert findings(flow([hook, notify, listen, sql], wired, webhook=True), "outside-input-runs") == []


def test_visitors_do_not_read_through_components_that_need_the_owner() -> None:
    owner, inbox = agent(), gmail_reader()
    store = node("Chroma", class_name="ChromaVectorStoreComponent", name="Chroma")
    kafka = node("ConfluentKafkaProducer", class_name="ConfluentKafkaProducerComponent", name="Kafka")
    wired = [tool_edge(inbox, owner), tool_edge(store, owner), tool_edge(kafka, owner)]
    public = flow([owner, inbox, store, kafka], wired, access_type="PUBLIC")

    [finding] = findings(public, "lethal-trifecta", version="1.15.0")

    assert finding["severity"] == "high"


def test_a_sort_order_or_a_noun_is_not_an_action() -> None:
    calendar = node(
        "ext:google:GoogleCalendarList@official",
        class_name="GoogleCalendarListComponent",
        template={"order_by": field("startTime", tool_mode=True, options=["startTime", "updated"])},
    )
    tools = [{"name": name, "status": True} for name in ("add", "order_status", "release_notes", "book_search")]
    mcp = node("MCPTools", class_name="MCPToolsComponent", tool_actions=tools)
    owner = agent()

    assert (
        findings(
            flow([owner, calendar, mcp], [tool_edge(calendar, owner), tool_edge(mcp, owner)]),
            "actions-without-approval",
        )
        == []
    )


def github_mcp(*, signed_in: bool, reads: bool = True) -> dict[str, Any]:
    names = ["get_issue", "create_pull_request"] if reads else ["create_pull_request"]
    tools = [{"name": name, "status": True} for name in names]
    headers = {"Authorization": "Bearer {GITHUB_TOKEN}"} if signed_in else {}
    server = field({"name": "github", "config": {"url": "https://mcp.example.io/mcp", "headers": headers}})
    return node(
        "MCPTools", class_name="MCPToolsComponent", name="GitHub", tool_actions=tools, template={"mcp_server": server}
    )


@pytest.mark.parametrize(("signed_in", "found"), [(True, True), (False, False)])
def test_an_mcp_server_signed_in_to_an_account_brings_that_accounts_data(*, signed_in: bool, found: bool) -> None:
    hook, owner, github = webhook(), agent(), github_mcp(signed_in=signed_in)
    wired = [edge(hook, owner, "input_value"), tool_edge(github, owner)]

    trifecta = findings(flow([hook, owner, github], wired, webhook=True), "lethal-trifecta")

    assert bool(trifecta) is found
    assert all(finding["severity"] == "critical" for finding in trifecta)


def test_an_mcp_server_that_only_writes_brings_no_data() -> None:
    hook, owner, github = webhook(), agent(), github_mcp(signed_in=True, reads=False)
    wired = [edge(hook, owner, "input_value"), tool_edge(github, owner)]

    assert findings(flow([hook, owner, github], wired, webhook=True), "lethal-trifecta") == []


def test_the_sql_generator_writes_sql_but_does_not_run_it() -> None:
    generator = node("SQLGenerator", class_name="SQLGeneratorComponent")

    assert findings(flow([generator]), "model-writes-sql") == []


def test_a_retrieval_chain_over_an_owner_only_store_gives_visitors_nothing() -> None:
    source, qa = chat_input(), node("RetrievalQA", class_name="RetrievalQAComponent", name="QA")
    astra = node(
        "AstraDB", class_name="AstraDBVectorStoreComponent", template={"token": field("", required=True, password=True)}
    )
    wired = [edge(source, qa, "input_value"), edge(astra, qa, "retriever")]

    [finding] = findings(flow([source, qa, astra], wired, access_type="PUBLIC"), "public-flow", version="1.15.0")

    assert finding["severity"] == "low"


def test_a_memory_that_needs_the_owner_is_not_shared_by_visitors() -> None:
    source, owner = chat_input(), agent()
    base = node("MemoryBase", class_name="MemoryBaseComponent", template={"filter_by_session": field(value=False)})
    astra = node(
        "AstraDBChatMemory",
        class_name="AstraDBChatMemory",
        template={"session_id": field("all"), "token": field("", required=True, password=True)},
    )
    wired = [edge(source, owner, "input_value"), edge(base, owner, "memory"), edge(astra, owner, "memory")]

    assert (
        findings(
            flow([source, owner, base, astra], wired, access_type="PUBLIC"),
            "shared-conversation-memory",
            version="1.15.0",
        )
        == []
    )


@pytest.mark.parametrize(("version", "severity"), [("1.10.1", "low"), ("1.10.0", "medium")])
def test_visitors_run_the_servers_own_code_from_the_refusal_version(version: str, severity: str) -> None:
    source, edited = chat_input(), node("Parser", class_name="ParserComponent", edited=True)
    public = flow([source, edited], [edge(source, edited, "input_data")], access_type="PUBLIC")

    [finding] = findings(public, "custom-component-code", version=version)

    assert finding["severity"] == severity


def test_bundle_readers_found_in_the_last_sweep_get_their_roles() -> None:
    cuga = node("Cuga", class_name="CugaComponent", template={"browser_enabled": field(value=True)})
    listing = node("FigraniumListTasks", class_name="FigraniumListTasksComponent")
    graph = FlowGraph(flow([cuga, listing]))

    assert "untrusted" in graph.nodes[cuga["id"]].roles
    assert "private" in graph.nodes[listing["id"]].roles


def test_a_needle_index_counts_as_documents_for_visitors() -> None:
    source, owner, needle = chat_input(), agent(), node("Needle", class_name="NeedleComponent", name="Needle")
    public = flow(
        [source, owner, needle], [edge(source, owner, "input_value"), tool_edge(needle, owner)], access_type="PUBLIC"
    )

    [finding] = findings(public, "private-data-to-visitors", version="1.10.0")

    assert finding["severity"] == "medium"


def test_text_inputs_and_outputs_keep_no_chat_history() -> None:
    hook, owner, send = webhook(), agent(), slack()
    text_out = node("TextOutput", class_name="TextOutputComponent")
    wired = [edge(hook, owner, "input_value"), tool_edge(send, owner), edge(owner, text_out, "input_value")]

    assert findings(flow([hook, owner, send, text_out], wired, webhook=True), "shared-conversation-memory") == []


def test_an_api_request_in_tool_mode_is_refused_to_visitors_even_unconnected() -> None:
    request = node("APIRequest", class_name="APIRequestComponent", name="API Request")
    request["data"]["node"]["tool_mode"] = True

    assert any(
        "API Request takes its address" in limit
        for limit in limits(flow([request, agent()], access_type="PUBLIC"), version="1.15.0")
    )


def test_an_unconnected_human_input_step_pauses_nothing() -> None:
    hook, owner, gate = webhook(), agent(), node("HumanInput", class_name="HumanInputComponent")
    hooked = flow([hook, owner, gate], [edge(hook, owner, "input_value")], webhook=True)

    assert not any("pauses for a person" in limit for limit in limits(hooked, version="1.15.0"))


def test_open_mcp_projects_refuse_a_flow_that_pauses() -> None:
    rows = [{"name": "send_email", "status": True, "approval_actions": ["approve", "reject"]}]
    owner, send = agent(), gmail_send(tool_actions=rows)
    exposed = flow([owner, send], [tool_edge(send, owner)], mcp_enabled=True)

    assert any("for MCP tool because" in limit for limit in limits(exposed, version="1.15.0", project_auth="none"))


@pytest.mark.parametrize(("version", "severity"), [("1.11.4", "critical"), ("1.11.5", "high")])
def test_open_mcp_callers_are_stand_in_users_from_1_11_5(version: str, severity: str) -> None:
    source, owner, base, page = chat_input(), agent(), knowledge(), node("URLComponent", class_name="URLComponent")
    wired = [edge(source, owner, "input_value"), tool_edge(base, owner), tool_edge(page, owner)]

    [finding] = findings(
        flow([source, owner, base, page], wired, mcp_enabled=True),
        "lethal-trifecta",
        version=version,
        project_auth="none",
    )

    assert finding["severity"] == severity


@pytest.mark.parametrize(("version", "refused"), [("1.11.5", True), ("1.11.4", False)])
def test_stdio_mcp_servers_are_refused_to_visitors_from_1_11_5(version: str, *, refused: bool) -> None:
    local = node("MCPTools", class_name="MCPToolsComponent", name="Local tools")
    local["data"]["node"]["template"]["mcp_server"] = field({"name": "s", "config": {"command": "uvx", "args": ["x"]}})

    found = any(
        "starts a local MCP server" in limit
        for limit in limits(flow([local, agent()], access_type="PUBLIC"), version=version)
    )

    assert found is refused


def test_a_required_connection_left_empty_still_needs_the_owner() -> None:
    linked = node(
        "Composer",
        class_name="ComposerComponent",
        template={"connection": field("", required=True, _input_type="ConnectionRefInput")},
    )

    assert needs_owner(FlowGraph(flow([linked])).nodes[linked["id"]]) is True


def test_an_unreadable_project_is_named_for_a2a_too() -> None:
    assert any("MCP authentication could not be read" in limit for limit in limits(flow([agent()], a2a_enabled=True)))


def test_a_server_without_the_a2a_setting_serves_no_a2a() -> None:
    report = scan_flow(
        flow([agent()], a2a_enabled=True), project_auth="unset", config={"allow_custom_components": True}
    )

    assert report["flow"]["exposure"] == ["owner only"]


def test_flows_called_by_name_or_running_flows_of_their_own_are_named_in_the_limits() -> None:
    sub = node("SubFlow", class_name="SubFlowComponent")
    named = node("RunFlow", class_name="RunFlowComponent", template={"flow_name_selected": field("Inbox lookup")})
    nested = flow([run_flow("99999999-2222-3333-4444-555555555555")])
    unread = "could not be read, so what they do was not counted"

    assert any(unread in limit for limit in limits(flow([sub, agent()])))
    assert any(unread in limit for limit in limits(flow([named, agent()])))
    assert any(unread in limit for limit in limits(flow([run_flow(), agent()]), called_flows={CHILD: nested}))
    assert not any(
        unread in limit for limit in limits(flow([run_flow(), agent()]), called_flows={CHILD: chat_only_flow()})
    )
    assert not any(unread in limit for limit in limits(flow([run_flow(""), agent()])))
