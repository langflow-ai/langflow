"""The MCP surface: scan_flow_security, the security_review prompt and the checklist resource."""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from lfx.mcp.client import LangflowAPIError
from lfx.mcp.server import client_scope, mcp
from lfx.mcp.tools._common import ToolCallError, ToolInputError
from mcp.shared.memory import create_connected_server_and_client_session

from tests.unit.mcp.fake_langflow import FakeLangflow
from tests.unit.mcp.flow_scan.flows import (
    FLOW_ID,
    agent,
    edge,
    field,
    flow,
    gmail_send,
    node,
    tool_edge,
    vector_store,
    web_search,
)

FLOW_PATH = f"/flows/{FLOW_ID}"


@pytest.fixture(autouse=True)
def _no_telemetry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DO_NOT_TRACK", "true")


def risky_flow() -> dict:
    owner, search, docs, mail = agent(), web_search(), vector_store(), gmail_send()
    return flow(
        [owner, search, docs, mail],
        [tool_edge(search, owner), tool_edge(docs, owner), tool_edge(mail, owner)],
    )


@pytest.fixture
def fake() -> FakeLangflow:
    return FakeLangflow()


async def test_scan_reads_the_flow_the_version_and_the_settings(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.flow_security import scan_flow_security

    fake.on("GET", FLOW_PATH, risky_flow())
    fake.on("GET", "/version", {"version": "1.10.0"})
    fake.on("GET", "/config", {"allow_custom_components": True, "custom_component_admin_only": False})

    async with client_scope(fake):
        report = await scan_flow_security(FLOW_ID.upper())

    rules = {finding["rule"] for finding in report["findings"]}
    assert {"lethal-trifecta", "outdated-langflow", "custom-code-open"} <= rules
    assert report["server"] == {"version": "1.10.0"}
    assert [request.method for request in fake.requests] == ["GET", "GET", "GET", "GET"]
    assert any(request.path.startswith("/authz/shares") for request in fake.requests)


async def test_scan_still_runs_when_the_server_hides_its_version_and_settings(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.flow_security import scan_flow_security

    fake.on("GET", FLOW_PATH, risky_flow())
    fake.on("GET", "/config", LangflowAPIError("GET /config failed (500)", status_code=500, detail="boom"))

    async with client_scope(fake):
        report = await scan_flow_security(FLOW_ID)

    assert report["server"] == {"version": "unknown"}
    assert any(finding["rule"] == "lethal-trifecta" for finding in report["findings"])


async def test_scan_still_runs_when_a_server_answer_is_not_json(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.flow_security import scan_flow_security

    def not_json(_request: object) -> None:
        msg = "Expecting value: line 1 column 1"
        raise ValueError(msg)

    fake.on("GET", FLOW_PATH, risky_flow())
    fake.on("GET", "/version", not_json)

    async with client_scope(fake):
        report = await scan_flow_security(FLOW_ID)

    assert report["server"] == {"version": "unknown"}


async def test_scan_explains_a_missing_flow(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.flow_security import scan_flow_security

    async with client_scope(fake):
        with pytest.raises(ToolCallError, match="Flow not found"):
            await scan_flow_security(FLOW_ID)


async def test_scan_rejects_an_id_that_is_not_a_uuid(fake: FakeLangflow) -> None:
    from lfx.mcp.tools.flow_security import scan_flow_security

    async with client_scope(fake):
        with pytest.raises(ToolInputError, match="flow_id must be a UUID"):
            await scan_flow_security("../flows/other")

    assert fake.requests == []


def test_scan_is_a_read_only_core_tool() -> None:
    from lfx.mcp.tool_meta import TOOL_META

    meta = TOOL_META["scan_flow_security"]

    assert meta.toolset == "core"
    assert meta.read_only
    assert not meta.destructive
    assert not meta.open_world


@asynccontextmanager
async def connected(fake: FakeLangflow):
    async with client_scope(fake), create_connected_server_and_client_session(mcp) as session:
        yield session


async def test_the_tool_works_through_a_real_mcp_session(fake: FakeLangflow) -> None:
    fake.on("GET", FLOW_PATH, risky_flow())

    async with connected(fake) as session:
        result = await session.call_tool("scan_flow_security", {"flow_id": FLOW_ID})
        bad = await session.call_tool("scan_flow_security", {"flow_id": "not-a-uuid"})

    assert not result.isError
    assert result.structuredContent is not None
    assert result.structuredContent["summary"]["high"] >= 1
    assert bad.isError


async def test_the_review_prompt_targets_a_flow_or_the_one_on_screen(fake: FakeLangflow) -> None:
    async with connected(fake) as session:
        prompts = (await session.list_prompts()).prompts
        aimed = await session.get_prompt("security_review", {"flow_id": FLOW_ID})
        open_flow = await session.get_prompt("security_review", {})

    [prompt] = [p for p in prompts if p.name == "security_review"]
    assert [argument.name for argument in prompt.arguments or []] == ["flow_id"]
    aimed_text = aimed.messages[0].content.text
    assert f"Use flow ID {FLOW_ID}." in aimed_text
    assert "Change nothing until the user says" in aimed_text
    assert "get_open_flows" in open_flow.messages[0].content.text


async def test_the_checklist_resource_is_served_as_markdown(fake: FakeLangflow) -> None:
    async with connected(fake) as session:
        resources = (await session.list_resources()).resources
        content = await session.read_resource("langflow://security/checklist")

    [resource] = [r for r in resources if str(r.uri) == "langflow://security/checklist"]
    assert resource.mimeType == "text/markdown"
    text = content.contents[0].text
    assert text.startswith("# Langflow flow security checklist")
    assert "Requires approval" in text


def _runner(child: str) -> dict:
    return node("RunFlow", class_name="RunFlowComponent", template={"flow_id_selected": field(child)})


async def test_called_flows_are_read_once_each_at_their_canonical_path(fake: FakeLangflow) -> None:
    upper, lower = "AAAAAAAA-2222-3333-4444-555555555555", "bbbbbbbb-2222-3333-4444-555555555555"
    owner, docs, crafted = agent(), vector_store(), _runner("../../users/me")
    runners = [_runner(upper), _runner(lower)]
    parent = flow([owner, docs, crafted, *runners], [tool_edge(docs, owner)] + [tool_edge(r, owner) for r in runners])
    fake.on("GET", FLOW_PATH, parent)
    search, result, source, mail = (
        web_search(),
        node("ChatOutput", class_name="ChatOutput"),
        node("ChatInput", class_name="ChatInput"),
        gmail_send(),
    )
    fake.on("GET", f"/flows/{upper.lower()}", flow([search, result], [edge(search, result, "input_value")]))
    fake.on("GET", f"/flows/{lower}", flow([source, mail], [edge(source, mail, "body")]))

    report = await _scan(fake)

    flow_reads = [request.path for request in fake.requests if request.path.startswith("/flows/")]
    assert sorted(flow_reads) == sorted([FLOW_PATH, f"/flows/{upper.lower()}", f"/flows/{lower}"])
    assert any(finding["rule"] == "lethal-trifecta" for finding in report["findings"])


@pytest.mark.parametrize(
    ("share", "named"),
    [
        ({"scope": "public", "permission_level": "read"}, True),
        ({"scope": "user", "permission_level": "execute"}, False),
        ({"scope": "public", "permission_level": 3}, False),
        ("public", False),
    ],
)
async def test_only_a_well_formed_public_share_is_named(fake: FakeLangflow, share: object, *, named: bool) -> None:
    fake.on("GET", FLOW_PATH, flow([agent()]))
    fake.on("GET", f"/authz/shares?resource_type=flow&resource_id={FLOW_ID}&scope=public", [share])

    report = await _scan(fake)

    assert any("has a public share" in limit for limit in report["limits"]) is named


async def test_a_flow_outside_any_project_is_open_to_a2a_without_a_project_read(fake: FakeLangflow) -> None:
    fake.on("GET", FLOW_PATH, flow([agent()], a2a_enabled=True))
    fake.on("GET", "/config", {"a2a_enabled": True})

    report = await _scan(fake)

    assert report["flow"]["exposure"] == ["A2A agent"]
    assert not [request for request in fake.requests if request.path.startswith("/mcp/project/")]


async def test_a_flow_not_served_to_agents_needs_no_project_read(fake: FakeLangflow) -> None:
    fake.on("GET", FLOW_PATH, {**flow([agent()]), "folder_id": "cccccccc-2222-3333-4444-555555555555"})

    await _scan(fake)

    assert not [request for request in fake.requests if request.path.startswith("/mcp/project/")]


async def _scan(fake: FakeLangflow) -> dict:
    from lfx.mcp.tools.flow_security import scan_flow_security

    async with client_scope(fake):
        return await scan_flow_security(FLOW_ID)


async def test_the_widest_public_share_decides_what_the_link_allows(fake: FakeLangflow) -> None:
    fake.on("GET", FLOW_PATH, flow([agent()], access_type="PUBLIC"))
    shares = [{"scope": "public", "permission_level": "read"}, {"scope": "public", "permission_level": "execute"}]
    fake.on("GET", f"/authz/shares?resource_type=flow&resource_id={FLOW_ID}&scope=public", shares)

    report = await _scan(fake)

    assert report["flow"]["exposure"] == ["public link"]


@pytest.mark.parametrize(
    ("created_at", "exposure"),
    [
        ("2026-12-02T00:00:00Z", ["public link"]),
        ("2026-11-30T00:00:00", ["owner only"]),
        ("2026-12-01T00:00:00.500000", ["owner only"]),
    ],
)
async def test_a_share_newer_than_the_flows_last_change_is_in_force(
    fake: FakeLangflow, created_at: str, exposure: list[str]
) -> None:
    fake.on("GET", FLOW_PATH, {**flow([agent()]), "updated_at": "2026-12-01T00:00:00"})
    fake.on("GET", "/version", {"version": "1.15.0"})
    share = {"scope": "public", "permission_level": "execute", "created_at": created_at}
    fake.on("GET", f"/authz/shares?resource_type=flow&resource_id={FLOW_ID}&scope=public", [share])

    report = await _scan(fake)

    assert report["flow"]["exposure"] == exposure


async def test_saved_mcp_server_settings_are_read_by_quoted_name(fake: FakeLangflow) -> None:
    tools = [{"name": "get_issue", "status": True}]
    server = node(
        "MCPTools",
        class_name="MCPToolsComponent",
        tool_actions=tools,
        template={"mcp_server": field({"name": "team/github", "config": {}})},
    )
    owner = agent()
    fake.on("GET", FLOW_PATH, flow([server, owner], [tool_edge(server, owner)]))

    report = await _scan(fake)

    assert fake.sent("GET", "/api/v2/mcp/servers/team%2Fgithub")
    assert any("could not be read" in limit for limit in report["limits"])
