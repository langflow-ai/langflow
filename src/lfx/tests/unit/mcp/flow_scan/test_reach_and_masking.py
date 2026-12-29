"""What reaches what (tools, Human Input, the cap, memories, owner-only components) and what the report masks."""

from __future__ import annotations

import json
from time import perf_counter
from typing import Any

import pytest
from lfx.mcp.flow_scan.findings import name_list
from lfx.mcp.flow_scan.reach import REACH_CAP
from lfx.mcp.flow_scan.scanner import scan_flow
from lfx.mcp.server import client_scope

from tests.unit.mcp.fake_langflow import FakeLangflow
from tests.unit.mcp.flow_scan.flows import (
    FLOW_ID,
    agent,
    chat_input,
    edge,
    field,
    flow,
    node,
    page_fetcher,
    tool_edge,
    web_search,
)


def findings(flow_json: dict[str, Any], rule: str, **scan: Any) -> list[dict[str, Any]]:
    return [finding for finding in scan_flow(flow_json, **scan)["findings"] if finding["rule"] == rule]


def webhook() -> dict[str, Any]:
    return node("Webhook", class_name="WebhookComponent", name="Webhook")


def slack() -> dict[str, Any]:
    return node("ext:slack:SlackSendMessage@official", class_name="SlackSendMessageComponent", name="Slack")


def gmail_reader() -> dict[str, Any]:
    return node("ext:google:GmailLoaderComponent@official", class_name="GmailLoaderComponent", name="Inbox")


def knowledge() -> dict[str, Any]:
    return node("KnowledgeBase", class_name="KnowledgeBaseComponent", name="Knowledge Base")


@pytest.mark.parametrize(("into_agent", "severity"), [(True, "critical"), (False, "high")])
def test_a_webhook_payload_makes_the_trifecta_critical_only_where_it_arrives(
    *, into_agent: bool, severity: str
) -> None:
    hook, owner, reader, base, send = webhook(), agent(), web_search(), knowledge(), slack()
    wired = [tool_edge(reader, owner), tool_edge(base, owner), tool_edge(send, owner)]
    wired += [edge(hook, owner, "input_value")] if into_agent else []

    [finding] = findings(flow([hook, owner, reader, base, send], wired, webhook=True), "lethal-trifecta")

    assert finding["severity"] == severity


def test_on_a_server_with_stand_in_visitors_the_owners_own_runs_keep_every_leg() -> None:
    source, owner, inbox, base, send = chat_input(), agent(), gmail_reader(), knowledge(), slack()
    wired = [
        edge(source, owner, "input_value"),
        tool_edge(inbox, owner),
        tool_edge(base, owner),
        tool_edge(send, owner),
    ]

    [finding] = findings(
        flow([source, owner, inbox, base, send], wired, access_type="PUBLIC"), "lethal-trifecta", version="1.15.0"
    )

    assert finding["severity"] == "high"
    assert "Inbox" in finding["evidence"]


def test_model_output_that_reaches_a_sender_is_a_way_out() -> None:
    reader, base, model, send = page_fetcher(), knowledge(), agent(), slack()
    wired = [tool_edge(reader, model), tool_edge(base, model), edge(model, send, "message")]

    assert findings(flow([reader, base, model, send], wired), "lethal-trifecta")


def test_a_retrieval_wrapper_sees_only_what_its_stores_hold() -> None:
    router = node("VectorStoreRouterAgent", class_name="VectorStoreRouterAgentComponent", name="Router")
    reader, send, store = web_search(), slack(), node("Chroma", class_name="ChromaVectorStoreComponent", name="Chroma")
    tools = [tool_edge(reader, router), tool_edge(send, router)]

    assert findings(flow([router, reader, send], tools), "lethal-trifecta") == []
    assert findings(
        flow([router, reader, send, store], [*tools, edge(store, router, "vectorstores")]), "lethal-trifecta"
    )


def test_what_an_agent_fetches_with_its_tools_reaches_what_it_writes_into() -> None:
    owner, reader = agent(), web_search()
    store = node("Chroma", class_name="ChromaVectorStoreComponent", name="Chroma")
    wired = flow([owner, reader, store], [tool_edge(reader, owner), edge(owner, store, "ingest_data")])

    [finding] = findings(wired, "untrusted-content-indexed")

    assert "Web Search" in finding["evidence"]


def test_a_human_input_step_does_not_hide_what_the_model_reads() -> None:
    page = node("URLComponent", class_name="URLComponent", name="URL")
    gate = node("HumanInput", class_name="HumanInputComponent", name="Review")
    owner, sql, send = agent(), node("SQLComponent", class_name="SQLComponent"), slack()
    wired = [edge(page, gate, "input_value"), edge(gate, owner, "input_value")]
    wired += [tool_edge(sql, owner), tool_edge(send, owner)]

    assert findings(flow([page, gate, owner, sql, send], wired), "lethal-trifecta")


def test_a_trigger_is_never_lost_behind_many_pages() -> None:
    hook, owner, base, send = webhook(), agent(), knowledge(), slack()
    pages = [node("URLComponent", class_name="URLComponent") for _ in range(REACH_CAP + 8)]
    wired = [edge(page, owner, "input_value") for page in pages] + [edge(hook, owner, "input_value")]
    wired += [tool_edge(base, owner), tool_edge(send, owner)]

    [finding] = findings(flow([*pages, owner, base, send, hook], wired, webhook=True), "lethal-trifecta")

    assert finding["severity"] == "critical"


def test_a_full_set_of_sources_is_not_taken_for_owner_documents_only() -> None:
    owner = agent()
    files = [node("File", class_name="FileComponent") for _ in range(REACH_CAP + 1)]
    wired = [edge(document, owner, "system_prompt") for document in files]

    [finding] = findings(flow([owner, *files], wired), "untrusted-text-in-instructions")

    assert finding["severity"] == "medium"
    assert "at least" in name_list(f"n{index}" for index in range(REACH_CAP))


def test_visitor_text_that_reaches_a_tool_visitors_can_use_makes_the_agent_finding_high() -> None:
    source, owner = chat_input(), agent()
    files = node("FileSystemTool", class_name="FileSystemToolComponent", template={"read_only": field(value=False)})
    public = flow(
        [source, owner, files], [edge(source, owner, "input_value"), tool_edge(files, owner)], access_type="PUBLIC"
    )

    [actions] = findings(public, "actions-without-approval", version="1.15.0")
    [access] = findings(public, "agent-file-system-access", version="1.15.0")

    assert actions["severity"] == "high"
    assert access["severity"] == "high"
    assert findings(public, "private-data-to-visitors", version="1.15.0")


def test_an_optional_secret_left_empty_keeps_a_store_open_to_visitors() -> None:
    source, owner, page = chat_input(), agent(), node("URLComponent", class_name="URLComponent", name="URL")
    secret = {"api_key": field("", password=True, load_from_db=True, _input_type="SecretStrInput")}
    qdrant = node("Qdrant", class_name="QdrantVectorStoreComponent", name="Qdrant", template=secret)
    wired = [edge(source, owner, "input_value"), tool_edge(qdrant, owner), tool_edge(page, owner)]

    [finding] = findings(
        flow([source, owner, qdrant, page], wired, access_type="PUBLIC"), "lethal-trifecta", version="1.15.0"
    )

    assert finding["severity"] == "critical"


def test_a_model_keeps_its_provider_key_but_not_its_database_password_for_visitors() -> None:
    source = chat_input()
    sql = node("SQLAgent", class_name="SQLAgentComponent", template={"database_uri": field("postgresql://db/app")})
    sql["data"]["node"]["template"]["api_key"] = field("", required=True, password=True)
    public = flow([source, sql], [edge(source, sql, "input_value")], access_type="PUBLIC")

    [finding] = findings(public, "model-writes-sql", version="1.15.0")

    assert finding["severity"] == "medium"


def test_a_url_tool_with_your_credentials_in_its_headers_carries_them_anywhere() -> None:
    headers = {"headers": field([{"key": "Authorization", "value": "Bearer {TOKEN}"}])}
    page = node("URLComponent", class_name="URLComponent", name="URL", template=headers)
    owner, search = agent(), node("SearXNGTool", class_name="SearXNGToolComponent", name="SearXNG")

    assert findings(flow([owner, page, search], [tool_edge(page, owner), tool_edge(search, owner)]), "lethal-trifecta")


def test_a_data_store_whose_operation_the_agent_picks_can_write() -> None:
    operation = field("Find", tool_mode=True, options=["Find", "Insert Many", "Delete Many"])
    store = node("AstraDBDataAPI", class_name="AstraDBDataAPIComponent", template={"operation": operation})
    transform = node("DataOperations", class_name="DataOperationsComponent")
    transform["data"]["node"]["template"]["operations"] = field("Select Keys", tool_mode=True, options=["Remove Keys"])
    owner = agent()

    wired = flow([owner, store, transform], [tool_edge(store, owner), tool_edge(transform, owner)])
    [finding] = findings(wired, "actions-without-approval")

    assert "AstraDBDataAPI" in finding["evidence"]
    assert "DataOperations" not in finding["evidence"]


def test_a_crewai_task_hands_its_text_to_the_agent_it_names() -> None:
    hook, task, crew_agent = webhook(), node("SequentialTask", class_name="SequentialTaskComponent"), agent()
    inbox, send = gmail_reader(), slack()
    wired = [edge(hook, task, "task_description"), edge(crew_agent, task, "agent")]
    wired += [tool_edge(inbox, crew_agent), tool_edge(send, crew_agent)]

    [finding] = findings(flow([hook, task, crew_agent, inbox, send], wired, webhook=True), "lethal-trifecta")

    assert finding["severity"] == "critical"


def test_an_external_memory_with_a_fixed_session_is_shared_by_public_visitors() -> None:
    source, owner = chat_input(), agent()
    redis = node(
        "RedisChatMemory", class_name="RedisIndexChatMemory", name="Redis", template={"session_id": field("all")}
    )
    public = flow(
        [source, owner, redis], [edge(source, owner, "input_value"), edge(redis, owner, "memory")], access_type="PUBLIC"
    )

    [finding] = findings(public, "shared-conversation-memory")

    assert finding["severity"] == "high"


def test_names_in_evidence_are_masked_even_next_to_a_field_name() -> None:
    source = node("ChatInput", class_name="ChatInput", name="Atendimento 529.982.247-25")
    sql = node("SQLComponent", class_name="SQLComponent", name="Bot password=Hunter2024xyz")
    public = flow([source, sql], [edge(source, sql, "query")], access_type="PUBLIC")

    report = json.dumps(scan_flow(public))

    assert "529.982.247-25" not in report
    assert "Hunter2024xyz" not in report


def test_a_huge_name_shared_by_many_findings_is_masked_once() -> None:
    tool = node("PythonREPLComponent", class_name="PythonREPLComponent", name="x" * 1_000_000)
    agents = [agent() for _ in range(60)]

    start = perf_counter()
    scan_flow(flow([tool, *agents], [tool_edge(tool, owner) for owner in agents]))

    assert perf_counter() - start < 5


def test_many_notify_and_listen_nodes_on_one_key_stay_small() -> None:
    notify = [node("Notify", class_name="NotifyComponent", template={"context_key": field("k")}) for _ in range(1500)]
    listen = [node("Listen", class_name="ListenComponent", template={"context_key": field("k")}) for _ in range(1500)]

    start = perf_counter()
    report = scan_flow(flow([*notify, *listen]))

    assert perf_counter() - start < 5
    assert report["flow"]["connections"] <= 3000


def test_many_guardrails_are_checked_in_one_walk() -> None:
    source, owner = chat_input(), agent()
    guards = [node("GuardrailValidatorV2", class_name="GuardrailValidatorV2Component") for _ in range(3000)]
    wired = [edge(source, guard, "input_text") for guard in guards] + [edge(guards[0], owner, "input_value")]

    start = perf_counter()
    scan_flow(flow([source, owner, *guards], wired, access_type="PUBLIC"))

    assert perf_counter() - start < 5


def test_an_iban_with_a_wrong_checksum_is_not_personal_data() -> None:
    from lfx.mcp.flow_scan.personal_data import find_personal_data

    assert find_personal_data("IBAN GB83 WEST 1234 5698 7654 32") == []
    assert find_personal_data("IBAN DE44 5001 0517 5407 3249 31")


async def test_the_tool_tells_an_unreadable_project_from_one_without_authentication() -> None:
    from lfx.mcp.tools.flow_security import scan_flow_security

    exposed = {**flow([agent()], mcp_enabled=True), "folder_id": "project-1"}
    unreadable, unset = FakeLangflow(), FakeLangflow()
    unreadable.on("GET", f"/flows/{FLOW_ID}", exposed)
    unset.on("GET", f"/flows/{FLOW_ID}", exposed)
    unset.on("GET", "/mcp/project/project-1", {"auth_settings": None, "tools": []})

    async with client_scope(unreadable):
        missing = await scan_flow_security(FLOW_ID)
    async with client_scope(unset):
        default = await scan_flow_security(FLOW_ID)

    assert any("MCP authentication could not be read" in limit for limit in missing["limits"])
    assert not any("MCP authentication could not be read" in limit for limit in default["limits"])


def test_past_the_cap_the_acting_tools_are_not_taken_for_all_the_untrusted_content() -> None:
    owner, search = agent(), web_search()
    posts = [
        node("APIRequest", class_name="APIRequestComponent", template={"method": field("POST")})
        for _ in range(REACH_CAP + 4)
    ]
    wired = [tool_edge(post, owner) for post in posts] + [tool_edge(search, owner)]

    [finding] = findings(flow([owner, *posts, search], wired), "actions-without-approval")

    assert finding["severity"] == "high"


def test_a_request_holding_your_credential_gives_visitors_nothing_from_1_12() -> None:
    headers = {"headers": field([{"key": "Authorization", "value": "Bearer {TOKEN}"}])}
    crm = node("APIRequest", class_name="APIRequestComponent", name="CRM", template=headers)
    source, prompt, model = (
        chat_input(),
        node("Prompt", class_name="PromptComponent"),
        node("LanguageModel", class_name="LanguageModelComponent"),
    )
    wired = [edge(crm, prompt, "context"), edge(prompt, model, "system_message"), edge(source, model, "input_value")]
    public = flow([crm, prompt, model, source], wired, access_type="PUBLIC")

    assert findings(public, "private-data-to-visitors", version="1.15.0") == []
    assert findings(public, "private-data-to-visitors", version="1.11.0")


def test_an_address_in_a_connection_string_is_masked_in_the_report_text() -> None:
    from lfx.mcp.flow_scan.detectors import redact_sensitive_text

    assert "maria.silva" not in redact_sensitive_text("mongodb://maria.silva@gmail.com:" + "Pw12345678@host/db")


def test_each_name_is_masked_once_and_a_long_id_is_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    from lfx.mcp.flow_scan import masking

    calls: list[str] = []
    monkeypatch.setattr(masking, "redact_sensitive_text", lambda text: calls.append(text) or text)
    masker = masking.Masker()

    masker.text("Agent")
    masker.text("Agent")

    assert calls == ["Agent"]
    assert masker.ident("n" * 1000) == "[hidden id]"
    assert masker.ident("n" * 400) == "n" * 400


def test_a_long_name_is_masked_past_the_cut_and_shown_short() -> None:
    from lfx.mcp.flow_scan.masking import Masker

    masker = Masker()
    straddling = masker.text("a " * 195 + "maria.souza@gmail.com and more")
    long_name = masker.text("n " * 450)

    assert "maria.souz" not in straddling
    assert len(long_name) == 401
    assert long_name.endswith("…")


async def test_the_tool_reads_public_shares_and_the_flows_run_as_tools() -> None:
    from lfx.mcp.tools.flow_security import scan_flow_security

    child_id = "11111111-2222-3333-4444-555555555555"
    hook, owner, send = webhook(), agent(), slack()
    runner = node("RunFlow", class_name="RunFlowComponent", template={"flow_id_selected": field(child_id)})
    parent = flow(
        [hook, owner, runner, send],
        [edge(hook, owner, "input_value"), tool_edge(runner, owner), tool_edge(send, owner)],
        webhook=True,
    )
    fake = FakeLangflow()
    fake.on("GET", f"/flows/{FLOW_ID}", parent)
    inbox, result = gmail_reader(), node("ChatOutput", class_name="ChatOutput")
    fake.on("GET", f"/flows/{child_id}", flow([inbox, result], [edge(inbox, result, "input_value")]))
    shares = f"/authz/shares?resource_type=flow&resource_id={FLOW_ID}&scope=public"
    fake.on("GET", shares, [{"scope": "public", "permission_level": "execute"}])

    async with client_scope(fake):
        report = await scan_flow_security(FLOW_ID)

    assert any("has a public share" in limit for limit in report["limits"])
    assert any(finding["rule"] == "lethal-trifecta" for finding in report["findings"])


def test_text_an_agent_fetched_and_put_in_instructions_names_the_agent_it_came_through() -> None:
    researcher, writer, search = agent(), agent(), web_search()
    researcher["data"]["node"]["display_name"] = "Researcher"
    wired = flow(
        [researcher, writer, search], [tool_edge(search, researcher), edge(researcher, writer, "system_prompt")]
    )

    [finding] = findings(wired, "untrusted-text-in-instructions")

    assert finding["evidence"].startswith("Web Search (through Researcher) → ")
