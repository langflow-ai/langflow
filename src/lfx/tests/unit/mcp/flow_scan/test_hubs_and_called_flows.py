"""Policies and Loop stand-ins, groups, flows run through Run Flow, shares, A2A and MCP servers."""

from __future__ import annotations

from time import perf_counter
from typing import Any

import pytest
from lfx.mcp.flow_scan.called_flows import called_flow_ids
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


def webhook() -> dict[str, Any]:
    return node("Webhook", class_name="WebhookComponent", name="Webhook")


def knowledge() -> dict[str, Any]:
    return node("KnowledgeBase", class_name="KnowledgeBaseComponent", name="Knowledge Base")


def sql() -> dict[str, Any]:
    return node("SQLComponent", class_name="SQLComponent", name="SQL")


def model() -> dict[str, Any]:
    return node("LanguageModel", class_name="LanguageModelComponent", name="Model")


def run_flow(child: str = CHILD) -> dict[str, Any]:
    return node("RunFlow", class_name="RunFlowComponent", name="Run Flow", template={"flow_id_selected": field(child)})


def feedback(source: dict[str, Any], loop: dict[str, Any]) -> dict[str, Any]:
    return {
        "source": source["id"],
        "target": loop["id"],
        "data": {"sourceHandle": {"name": "text_output"}, "targetHandle": {"name": "item", "type": "other"}},
    }


def policies() -> dict[str, Any]:
    return node("Policies", class_name="PoliciesComponent", name="Policies")


def inbox() -> dict[str, Any]:
    return node("ext:google:GmailLoaderComponent@official", class_name="GmailLoaderComponent", name="Inbox")


def test_many_policies_tools_and_agents_scan_in_linear_time() -> None:
    guard, tools = policies(), [gmail_send(name=f"Send {n}") for n in range(600)]
    agents = [agent() for _ in range(600)]
    wired = [edge(tool, guard, "in_tools") for tool in tools] + [tool_edge(guard, owner) for owner in agents]

    started = perf_counter()
    report = scan_flow(flow([guard, *tools, *agents], wired))

    assert perf_counter() - started < 5
    # Each agent: one finding for its unapproved sends, one for its 600 tools; Policies runs owner code once.
    assert report["summary"]["total"] == 1201


def test_chained_policies_keep_the_tools_they_wrap() -> None:
    outer, inner, owner, mail, reader = policies(), policies(), agent(), gmail_send(name="Send"), inbox()
    base, hook = knowledge(), webhook()
    wired = [edge(mail, inner, "in_tools"), edge(reader, inner, "in_tools"), edge(inner, outer, "in_tools")]
    wired += [tool_edge(outer, owner), tool_edge(base, owner), edge(hook, owner, "input_value")]
    guarded = flow([outer, inner, owner, mail, reader, base, hook], wired, webhook=True)

    [trifecta] = findings(guarded, "lethal-trifecta")
    [action] = findings(guarded, "actions-without-approval")

    assert trifecta["severity"] == "critical"
    assert "Send" in action["evidence"]


def test_many_loop_feedbacks_and_readers_scan_in_linear_time() -> None:
    loop, hook, models, readers = node("Loop", class_name="LoopComponent"), webhook(), [], []
    wired = [edge(hook, loop, "data")]
    for _ in range(400):
        body, sink = model(), sql()
        models.append(body)
        readers.append(sink)
        wired += [edge(loop, body, "input_value", output="item"), feedback(body, loop)]
        wired.append(edge(loop, sink, "query", output="done"))

    started = perf_counter()
    report = scan_flow(flow([loop, hook, *models, *readers], wired, webhook=True))

    assert perf_counter() - started < 5
    assert report["flow"]["components"] == 802
    # Each reader: the model's output and the webhook's own text reach its query.
    assert report["summary"]["total"] == 801


def test_a_finding_through_a_loop_points_at_the_real_loop() -> None:
    loop, body, sink = node("Loop", class_name="LoopComponent"), model(), sql()
    wired = [
        edge(loop, body, "input_value", output="item"),
        feedback(body, loop),
        edge(loop, sink, "query", output="done"),
    ]

    [finding] = findings(flow([loop, body, sink], wired), "model-output-runs")

    assert {component["id"] for component in finding["components"]} <= {loop["id"], body["id"], sink["id"]}


def test_a_loop_body_inside_a_group_still_hands_back_its_output() -> None:
    loop, inner, sink = node("Loop", class_name="LoopComponent"), model(), sql()
    group = node("GroupNode", class_name="GroupNode", name="Body")
    group["data"]["node"]["flow"] = {"data": {"nodes": [inner], "edges": []}}
    group["data"]["node"]["outputs"] = [{"name": "text_output", "proxy": {"id": inner["id"], "name": "text_output"}}]
    wired = [feedback(group, loop), edge(loop, sink, "query", output="done")]

    assert findings(flow([loop, group, sink], wired), "model-output-runs")


def test_an_edge_into_a_group_inside_a_group_reaches_the_component() -> None:
    hook, repl = webhook(), node("SQLComponent", class_name="SQLComponent", name="SQL")
    inner = node("GroupNode", class_name="GroupNode", name="Inner")
    inner["data"]["node"]["flow"] = {"data": {"nodes": [repl], "edges": []}}
    inner["data"]["node"]["template"] = {"query_inner": {"proxy": {"id": repl["id"], "field": "query"}}}
    outer = node("GroupNode", class_name="GroupNode", name="Outer")
    outer["data"]["node"]["flow"] = {"data": {"nodes": [inner], "edges": []}}
    into = {
        "source": hook["id"],
        "target": outer["id"],
        "data": {"targetHandle": {"fieldName": "query_outer", "proxy": {"id": inner["id"], "field": "query_inner"}}},
    }

    [finding] = findings(flow([hook, outer], [into], webhook=True), "outside-input-runs")

    assert finding["severity"] == "critical"


def test_a_group_output_without_a_proxy_comes_from_its_last_component() -> None:
    hook, first, last, sink = (
        webhook(),
        node("Parser", class_name="ParserComponent"),
        node("Prompt", class_name="PromptComponent"),
        sql(),
    )
    group = node("GroupNode", class_name="GroupNode", name="Steps")
    group["data"]["node"]["flow"] = {"data": {"nodes": [first, last], "edges": [edge(first, last, "template")]}}
    wired = [edge(hook, first, "input_data"), edge(group, sink, "query", output="unnamed")]

    assert findings(flow([hook, group, sink], wired, webhook=True), "outside-input-runs")


def test_a_handle_without_a_field_name_is_an_edge_unless_it_feeds_a_loop() -> None:
    hook, owner, base, mail = webhook(), agent(), knowledge(), gmail_send()
    unnamed = {"source": hook["id"], "target": owner["id"], "data": {"targetHandle": {"name": "input_value"}}}
    wired = [unnamed, tool_edge(base, owner), tool_edge(mail, owner)]

    assert findings(flow([hook, owner, base, mail], wired, webhook=True), "lethal-trifecta")


def test_a_run_flow_with_no_flow_selected_neither_sends_nor_acts() -> None:
    owner, search, empty = agent(), web_search(), run_flow("")

    assert (
        findings(
            flow([owner, search, empty], [tool_edge(search, owner), tool_edge(empty, owner)]),
            "actions-without-approval",
        )
        == []
    )


def test_a_run_flow_inside_a_group_is_read() -> None:
    group = node("GroupNode", class_name="GroupNode", name="Steps")
    group["data"]["node"]["flow"] = {"data": {"nodes": [run_flow()], "edges": []}}

    assert called_flow_ids(flow([group])) == [CHILD]


def research_child() -> dict[str, Any]:
    source, prompt, base, page, writer, result = (
        chat_input(),
        node("Prompt", class_name="PromptComponent"),
        knowledge(),
        node("URLComponent", class_name="URLComponent", template={"urls": field(["https://docs.example.com"])}),
        model(),
        chat_output(),
    )
    wired = [edge(source, prompt, "question"), edge(base, prompt, "context"), edge(page, prompt, "docs")]
    wired += [edge(prompt, writer, "input_value"), edge(writer, result, "input_value")]
    return flow([source, prompt, base, page, writer, result], wired)


def test_a_child_that_only_fetches_a_fixed_page_sends_nothing() -> None:
    hook, runner, out = webhook(), run_flow(), chat_output()
    parent = flow(
        [hook, runner, out], [edge(hook, runner, "input_value"), edge(runner, out, "input_value")], webhook=True
    )
    owner, base = agent(), knowledge()
    tool = flow([owner, base, runner], [tool_edge(base, owner), tool_edge(runner, owner)])

    assert findings(parent, "lethal-trifecta", called_flows={CHILD: research_child()}) == []
    assert findings(tool, "lethal-trifecta", called_flows={CHILD: research_child()}) == []
    assert findings(tool, "actions-without-approval", called_flows={CHILD: research_child()}) == []


@pytest.mark.parametrize(
    ("sink", "field_name", "severity"),
    [
        (node("SQLComponent", class_name="SQLComponent"), "query", "critical"),
        (node("PythonREPLComponent", class_name="PythonREPLComponent"), "python_code", "critical"),
    ],
)
def test_a_child_that_runs_its_input_is_run_by_whoever_reaches_the_run_flow(
    sink: dict[str, Any], field_name: str, severity: str
) -> None:
    source = chat_input()
    child = flow([source, sink], [edge(source, sink, field_name)])
    hook, runner = webhook(), run_flow()
    parent = flow([hook, runner], [edge(hook, runner, "ChatInput~input_value")], webhook=True)

    [finding] = findings(parent, "outside-input-runs", called_flows={CHILD: child})

    assert finding["severity"] == severity
    assert findings(flow([run_flow()]), "outside-input-runs", called_flows={CHILD: child}) == []


def test_a_child_sender_counts_only_when_its_input_or_a_model_drives_it() -> None:
    source, fixed, mail, constant = (
        chat_input(),
        node("Prompt", class_name="PromptComponent"),
        gmail_send(),
        gmail_send(),
    )
    driven = flow([source, mail], [edge(source, mail, "body")])
    idle = flow([fixed, constant], [edge(fixed, constant, "body")])
    owner, base, search, runner = agent(), knowledge(), web_search(), run_flow()
    parent = flow(
        [owner, base, search, runner], [tool_edge(base, owner), tool_edge(search, owner), tool_edge(runner, owner)]
    )

    assert findings(parent, "lethal-trifecta", called_flows={CHILD: driven})
    assert findings(parent, "lethal-trifecta", called_flows={CHILD: idle}) == []


def test_a2a_callers_do_not_bring_trigger_text_into_their_own_runs() -> None:
    rows = [{"name": "send_email", "status": True, "approval_actions": ["approve", "reject"]}]
    trigger = node("InboundWebhookTrigger", class_name="InboundWebhookTriggerComponent", name="Trigger")
    owner, store, mail = agent(), node("Chroma", class_name="ChromaVectorStoreComponent"), gmail_send(tool_actions=rows)
    wired = [edge(trigger, owner, "input_value"), tool_edge(store, owner), tool_edge(mail, owner)]
    a2a = flow([trigger, owner, store, mail], wired, a2a_enabled=True)

    found = findings(a2a, "lethal-trifecta", version="1.11.4", project_auth="unset", config={"a2a_enabled": True})

    assert all(finding["severity"] != "critical" for finding in found)


def test_an_unpublished_flow_may_turn_a2a_callers_away() -> None:
    open_a2a = {"project_auth": "unset", "config": {"a2a_enabled": True}}
    note = "If this flow was published and later unpublished"

    assert any(
        note in limit for limit in scan_flow(flow([agent()], a2a_enabled=True), version="1.15.0", **open_a2a)["limits"]
    )
    assert not any(
        note in limit for limit in scan_flow(flow([agent()], a2a_enabled=True), version="1.13.3", **open_a2a)["limits"]
    )
    published = flow([agent()], a2a_enabled=True, access_type="PUBLIC")
    assert not any(note in limit for limit in scan_flow(published, version="1.15.0", **open_a2a)["limits"])


def mcp_server(
    name: str, *, config: dict[str, Any] | None = None, actions: tuple[str, ...] = ("get_issue", "create_pull_request")
) -> dict[str, Any]:
    tools = [{"name": action, "status": True} for action in actions]
    value = {"name": name, "config": config or {}}
    return node(
        "MCPTools", class_name="MCPToolsComponent", name=name, tool_actions=tools, template={"mcp_server": field(value)}
    )


def hooked(server: dict[str, Any]) -> dict[str, Any]:
    hook, owner = webhook(), agent()
    return flow([hook, owner, server], [edge(hook, owner, "input_value"), tool_edge(server, owner)], webhook=True)


def test_a_server_saved_in_settings_with_a_token_reads_an_account() -> None:
    settings = {"github": {"command": "uvx", "args": ["github-mcp"], "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "*****"}}}

    [finding] = findings(hooked(mcp_server("github")), "lethal-trifecta", mcp_servers=settings)

    assert finding["severity"] == "critical"
    assert findings(hooked(mcp_server("github")), "lethal-trifecta") == []


@pytest.mark.parametrize(
    ("name", "config"),
    [
        ("context7", {"url": "https://mcp.context7.com/mcp", "env": {"DEFAULT_MINIMUM_TOKENS": "10000"}}),
        ("docs", {"command": "uvx", "args": ["some-mcp"], "env": {"TOKENIZERS_PARALLELISM": "false"}}),
        (
            "brave",
            {
                "command": "npx",
                "args": ["@modelcontextprotocol/server-brave-search"],
                "env": {"BRAVE_API_KEY": "x" * 30},
            },
        ),
    ],
)
def test_public_data_servers_and_settings_named_like_tokens_read_no_account(name: str, config: dict[str, Any]) -> None:
    server = mcp_server(name, config=config, actions=("get_library_docs", "search_docs"))

    assert findings(hooked(server), "lethal-trifecta") == []


def test_unread_server_settings_are_named_in_the_limits() -> None:
    report = scan_flow(hooked(mcp_server("github")), mcp_servers={"github": None})
    quiet = scan_flow(hooked(mcp_server("context7", actions=("get_library_docs",))), mcp_servers={"context7": None})

    assert any("could not be read" in limit and "github" in limit for limit in report["limits"])
    assert not any("saved settings of MCP server" in limit for limit in quiet["limits"])


@pytest.mark.parametrize(
    ("config", "refused"),
    [({"mode": "SSE", "command": "uvx", "url": "https://x.io/sse"}, False), ({"mode": "Stdio"}, True)],
)
def test_stdio_is_read_the_way_langflow_reads_it(config: dict[str, Any], *, refused: bool) -> None:
    server = mcp_server("local", config=config)

    limits = scan_flow(flow([server, agent()], access_type="PUBLIC"), version="1.15.0")["limits"]

    assert any("starts a local MCP server" in limit for limit in limits) is refused


def test_a_long_display_name_is_capped() -> None:
    long_named = node("Prompt", class_name="PromptComponent", name="n" * 5000)

    assert len(FlowGraph(flow([long_named])).nodes[long_named["id"]].name) == 1000


def test_the_model_that_judges_for_policies_sends_nothing_itself() -> None:
    from lfx.mcp.flow_scan import scanner
    from lfx.mcp.flow_scan.legs import model_legs

    guard, judge, owner, mail = policies(), model(), agent(), gmail_send()
    wired = [edge(mail, guard, "in_tools"), edge(judge, guard, "model"), tool_edge(guard, owner)]
    ctx = scanner._context(
        flow([guard, judge, owner, mail], wired),
        version=None,
        config={},
        project_auth=None,
        public_share=None,
        share_in_force=False,
        called={},
        mcp_servers={},
    )

    legs = model_legs(ctx)

    assert not legs[judge["id"]].owner.outbound
    assert legs[owner["id"]].owner.outbound


def test_a_child_fetch_of_a_fixed_address_sends_nothing_even_when_its_input_reaches_it() -> None:
    source = chat_input()
    page = node("URLComponent", class_name="URLComponent", template={"urls": field(["https://docs.example.com"])})
    result = chat_output()
    child = flow([source, page, result], [edge(source, page, "format"), edge(page, result, "input_value")])
    owner, base, runner = agent(), knowledge(), run_flow()
    parent = flow([owner, base, runner], [tool_edge(base, owner), tool_edge(runner, owner)])

    assert findings(parent, "lethal-trifecta", called_flows={CHILD: child}) == []


def test_a_server_found_by_its_field_type_is_still_a_local_server() -> None:
    renamed = {"server": {"type": "mcp", "value": {"name": "local", "config": {"command": "uvx", "args": ["x"]}}}}
    server = node("MCPTools", class_name="MCPToolsComponent", name="local", template=renamed)

    limits = scan_flow(flow([server, agent()], access_type="PUBLIC"), version="1.15.0")["limits"]

    assert any("starts a local MCP server" in limit for limit in limits)
