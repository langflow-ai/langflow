"""The graph view the rules read: parsing saved flows as they really are."""

from __future__ import annotations

from typing import Any

import pytest
from lfx.mcp.flow_scan.component_roles import (
    AGENT,
    CODE,
    FETCH,
    LLM,
    OUTBOUND,
    PRIVATE,
    UNTRUSTED,
    normalize_component_name,
    roles_for,
)
from lfx.mcp.flow_scan.context import ScanContext
from lfx.mcp.flow_scan.flow_graph import FlowGraph
from lfx.mcp.flow_scan.legs import model_legs

from tests.unit.mcp.flow_scan.flows import agent, chat_input, edge, flow, gmail_send, node, note, tool_edge


@pytest.mark.parametrize(
    ("raw", "normalized"),
    [
        ("ext:slack:SlackSendAsUserComponent@official", "slacksendasuser"),
        ("AgentComponent", "agent"),
        ("URLComponent", "url"),
        ("Component", "component"),
        ("", ""),
    ],
)
def test_component_names_are_normalized(raw: str, normalized: str) -> None:
    assert normalize_component_name(raw) == normalized


@pytest.mark.parametrize(
    ("class_name", "type_name", "expected", "absent"),
    [
        ("AgentComponent", "Agent", {AGENT, LLM}, {OUTBOUND}),
        ("GmailSendEmailComponent", "ext:gmail:GmailSendEmailComponent@official", {OUTBOUND}, {UNTRUSTED}),
        ("GmailLoaderComponent", "ext:gmail:GmailLoaderComponent@official", {UNTRUSTED, PRIVATE}, {OUTBOUND}),
        ("SlackReadChannelComponent", "ext:slack:SlackReadChannelComponent@official", {UNTRUSTED, PRIVATE}, set()),
        ("PineconeVectorStoreComponent", "ext:pinecone:PineconeVectorStoreComponent@official", {PRIVATE}, set()),
        ("ParserComponent", "parser", set(), {OUTBOUND, LLM}),
        ("CreateDataComponent", "CreateData", set(), {OUTBOUND}),
        ("ChatOpenAIComponent", "OpenAIModel", {LLM}, set()),
        ("OpenAIEmbeddingsComponent", "OpenAIEmbeddings", set(), {LLM}),
        ("WebhookComponent", "Webhook", {UNTRUSTED}, set()),
        (
            "JiraOnIssueCreatedTriggerComponent",
            "ext:jira:JiraOnIssueCreatedTriggerComponent@official",
            {UNTRUSTED},
            {OUTBOUND},
        ),
        ("UpdateDataComponent", "UpdateData", set(), {OUTBOUND}),
        ("NotifyComponent", "Notify", set(), {OUTBOUND}),
        ("KnowledgeComponent", "Knowledge", {PRIVATE}, {UNTRUSTED}),
    ],
)
def test_roles_come_from_names_and_bundle_verbs(
    class_name: str, type_name: str, expected: set[str], absent: set[str]
) -> None:
    roles = roles_for(class_name, type_name)

    assert expected <= roles
    assert not (absent & roles)


@pytest.mark.parametrize(
    ("class_name", "type_name", "expected", "absent"),
    [
        ("TavilySearchComponent", "TavilySearchComponent", {UNTRUSTED}, set()),
        ("FirecrawlScrapeApi", "FirecrawlScrapeApi", {UNTRUSTED}, set()),
        ("AutomatioReadPage", "AutomatioReadPageComponent", {UNTRUSTED, FETCH}, set()),
        ("AutomatioTask", "AutomatioTaskComponent", {UNTRUSTED, FETCH}, set()),
        ("AutomatioSearch", "AutomatioSearchComponent", {UNTRUSTED}, {FETCH, OUTBOUND}),
        ("GoogleSearchAPICore", "GoogleSearchAPICore", {UNTRUSTED}, set()),
        ("DuckDuckGoSearchComponent", "DuckDuckGoSearchComponent", {UNTRUSTED}, set()),
        ("ElasticsearchVectorStoreComponent", "Elasticsearch", {PRIVATE}, {UNTRUSTED}),
        ("GoogleDriveComponent", "GoogleDriveComponent", {UNTRUSTED, PRIVATE}, {OUTBOUND}),
        ("GleanSearchAPIComponent", "GleanSearchAPIComponent", {UNTRUSTED, PRIVATE}, set()),
        ("NotionPageCreator", "NotionPageCreator", {OUTBOUND}, set()),
        ("PlivoSendSMSComponent", "PlivoSendSMSComponent", {OUTBOUND}, set()),
        ("CodeActAgentSmolagents", "CodeActAgentSmolagents", {CODE}, set()),
        ("CustomComponent", "CustomComponent", {CODE}, set()),
        ("JsonAgentComponent", "JsonAgent", {AGENT}, {CODE}),
    ],
)
def test_web_readers_services_and_code_runners_get_roles(
    class_name: str, type_name: str, expected: set[str], absent: set[str]
) -> None:
    roles = roles_for(class_name, type_name)

    assert expected <= roles
    assert not (absent & roles)


@pytest.mark.parametrize(
    ("actions", "expected", "absent"),
    [
        (["GMAIL_SEND_EMAIL"], {OUTBOUND}, set()),
        (["GMAIL_FETCH_EMAILS"], {UNTRUSTED, PRIVATE}, {OUTBOUND}),
    ],
)
def test_service_wrappers_take_roles_from_their_actions(
    actions: list[str], expected: set[str], absent: set[str]
) -> None:
    roles = roles_for("ComposioGmailAPIComponent", "ComposioGmailAPIComponent", action_names=actions)

    assert expected <= roles
    assert not (absent & roles)


def test_a_service_wrapper_reads_its_picked_action_and_enabled_tool_actions() -> None:
    picked = node(
        "ComposioGmailAPIComponent",
        class_name="ComposioGmailAPIComponent",
        template={"action_button": {"value": [{"name": "GMAIL_SEND_EMAIL"}]}},
    )
    disabled = node(
        "ComposioGmailAPIComponent",
        class_name="ComposioGmailAPIComponent",
        tool_actions=[{"name": "GMAIL_SEND_EMAIL", "status": False}],
    )

    graph = FlowGraph(flow([picked, disabled]))

    assert OUTBOUND in graph.nodes[picked["id"]].roles
    assert OUTBOUND not in graph.nodes[disabled["id"]].roles


@pytest.mark.parametrize(("model_type", "is_model"), [("language", True), ("decision", True), ("embedding", False)])
def test_only_language_model_pickers_make_a_component_a_model(model_type: str, *, is_model: bool) -> None:
    store = node(
        "Thing",
        class_name="ThingComponent",
        template={"model": {"_input_type": "ModelInput", "model_type": model_type}},
    )

    assert (LLM in FlowGraph(flow([store])).nodes[store["id"]].roles) is is_model


def test_a_deeply_nested_handle_string_does_not_crash_the_parse() -> None:
    source, target = agent(), agent()
    raw = {"source": source["id"], "target": target["id"], "targetHandle": "{" + "œaœ:{" * 10_000 + "}"}

    graph = FlowGraph(flow([source, target], [raw]))

    assert len(graph.edges) == 1


def test_a_model_input_field_makes_any_component_a_model() -> None:
    assert LLM in roles_for("MyThingComponent", "MyThing", has_model_input=True)


def test_notes_are_not_components_and_dangling_edges_are_dropped() -> None:
    source, target = chat_input(), agent()
    ghost = {"id": "gone-1"}
    graph = FlowGraph(
        flow(
            [source, target, note("remember to add guardrails")],
            [edge(source, target, "input_value"), edge(ghost, target, "tools")],
        )
    )

    assert set(graph.nodes) == {source["id"], target["id"]}
    assert len(graph.edges) == 1


def test_edges_saved_with_string_handles_are_read() -> None:
    tool, owner = gmail_send(), agent()
    raw = {
        "source": tool["id"],
        "target": owner["id"],
        "sourceHandle": "{œdataTypeœ:œGmailœ,œidœ:œ" + tool["id"] + "œ,œnameœ:œcomponent_as_toolœ}",
        "targetHandle": "{œfieldNameœ:œtoolsœ,œidœ:œ" + owner["id"] + "œ}",
    }

    graph = FlowGraph(flow([tool, owner], [raw]))

    assert [tool_node.id for tool_node in graph.tools_of(owner["id"])] == [tool["id"]]
    assert graph.edges[0].output == "component_as_tool"


@pytest.mark.parametrize(
    "broken",
    [
        None,
        [],
        "not a flow",
        {"data": None},
        {"data": {"nodes": "x", "edges": 5}},
        {"data": {"nodes": [None, 3, "a", {"id": None}, {"id": "n1", "data": "bad"}], "edges": [None, {"source": 1}]}},
        {"data": {"nodes": [{"id": "n1", "data": {"node": {"template": "bad", "metadata": []}}}], "edges": []}},
        {"data": {"nodes": [], "edges": [{"source": "a", "target": "b", "data": {"targetHandle": "{not json"}}]}},
    ],
)
def test_malformed_flows_parse_without_errors(broken: Any) -> None:
    graph = FlowGraph(broken)

    assert graph.exposure() == []
    assert all(node_id for node_id in graph.nodes)


def test_reachability_survives_cycles_and_skips_tool_edges() -> None:
    first, second, third, tool = agent(), agent(), agent(), gmail_send()
    graph = FlowGraph(
        flow(
            [first, second, third, tool],
            [
                edge(first, second, "input_value"),
                edge(second, third, "input_value"),
                edge(third, first, "input_value"),
                tool_edge(tool, first),
            ],
        )
    )

    assert graph.downstream_of_any([first["id"]]) == {first["id"], second["id"], third["id"]}
    assert graph.data_sources(first["id"]) == [third["id"]]
    assert [node.id for node in graph.tools_of(first["id"])] == [tool["id"]]


def test_a_tool_of_a_sub_agent_is_a_way_out_for_the_lead_agent() -> None:
    lead, helper, mail = agent(), agent(), gmail_send()
    graph = FlowGraph(flow([lead, helper, mail], [tool_edge(helper, lead), tool_edge(mail, helper)]))

    legs = model_legs(ScanContext(graph=graph, exposure=[]))

    assert mail["id"] in {node.id for node in legs[lead["id"]].owner.outbound}
    assert graph.used_as_tool(helper["id"])
    assert not graph.used_as_tool(lead["id"])


def test_agents_that_are_each_others_tools_do_not_loop() -> None:
    first, second, mail = agent(), agent(), gmail_send()
    graph = FlowGraph(
        flow([first, second, mail], [tool_edge(first, second), tool_edge(second, first), tool_edge(mail, second)])
    )

    legs = model_legs(ScanContext(graph=graph, exposure=[]))

    assert mail["id"] in {node.id for node in legs[first["id"]].owner.outbound}


@pytest.mark.parametrize(
    ("settings", "nodes", "exposure"),
    [
        ({}, [], []),
        ({"access_type": "PUBLIC"}, [], ["public link"]),
        ({"webhook": True}, [], ["webhook"]),
        ({}, [node("Webhook", class_name="WebhookComponent")], ["webhook"]),
        (
            {},
            [node("ext:gmail:GmailNewEmailTrigger@official", class_name="GmailNewEmailTrigger")],
            ["external event trigger"],
        ),
        ({}, [node("ScheduleTrigger", class_name="ScheduleTriggerComponent")], []),
        ({"mcp_enabled": True, "a2a_enabled": True}, [], []),
    ],
)
def test_exposure_names_who_besides_the_owner_can_send_input(
    settings: dict[str, Any], nodes: list[dict[str, Any]], exposure: list[str]
) -> None:
    assert FlowGraph(flow(nodes, **settings)).exposure() == exposure


def test_mcp_and_a2a_count_as_exposure_only_when_the_project_needs_no_key() -> None:
    graph = FlowGraph(flow([], mcp_enabled=True, a2a_enabled=True))

    assert graph.exposure(mcp_open=True, a2a_open=True) == ["MCP tool", "A2A agent"]
    assert graph.exposure(a2a_open=True) == ["A2A agent"]
    assert graph.exposure() == []


def test_components_inside_a_group_are_read() -> None:
    inner_agent, inner_mail = agent(), gmail_send()
    group = node("GroupNode", class_name="GroupNode", name="Group")
    group["data"]["node"]["flow"] = {
        "data": {"nodes": [inner_agent, inner_mail], "edges": [tool_edge(inner_mail, inner_agent)]}
    }

    graph = FlowGraph(flow([group]))

    assert {inner_agent["id"], inner_mail["id"]} <= set(graph.nodes)
    assert [tool.id for tool in graph.tools_of(inner_agent["id"])] == [inner_mail["id"]]


def test_groups_nested_without_end_stop_at_a_fixed_depth() -> None:
    outer = node("GroupNode", class_name="GroupNode")
    cursor = outer
    for _ in range(50):
        child = node("GroupNode", class_name="GroupNode")
        cursor["data"]["node"]["flow"] = {"data": {"nodes": [child], "edges": []}}
        cursor = child

    assert len(FlowGraph(flow([outer])).nodes) == 6
