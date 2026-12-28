from __future__ import annotations

import pytest
from lfx.mcp.server import client_scope
from lfx.mcp.tools import navigation
from lfx.mcp.tools._common import ToolCallError, ToolInputError

from tests.unit.mcp.fake_langflow import FakeLangflow, api_error

NAVIGATION = "/flows/events/navigation"
REQUEST_ID = "6f1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
FLOW_ID = "1c2d3e4f-5a6b-4c7d-8e9f-0a1b2c3d4e5f"


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeLangflow:
    monkeypatch.setattr(navigation, "_POLL_SECONDS", 0)
    return FakeLangflow()


def _request(status: str, page: str = "settings") -> dict:
    return {"id": REQUEST_ID, "page": page, "flow_id": None, "status": status}


def _statuses(*statuses: str):
    remaining = list(statuses)
    return lambda _request_sent: _request(remaining.pop(0) if len(remaining) > 1 else remaining[0])


async def test_open_page_waits_until_a_tab_opens_it(fake: FakeLangflow) -> None:
    fake.on("POST", NAVIGATION, _request("pending"))
    fake.on("GET", f"{NAVIGATION}/{REQUEST_ID}", _statuses("pending", "opened"))
    async with client_scope(fake):
        result = await navigation.open_page("model_providers")

    assert result == {"destination": "model_providers", "status": "opened"}
    assert fake.sent("POST", NAVIGATION)[0].json == {"page": "model_providers"}
    assert len(fake.sent("GET", f"{NAVIGATION}/{REQUEST_ID}")) == 2


@pytest.mark.parametrize(("status", "said"), [("expired", "bring a Langflow tab"), ("unavailable", "turned off")])
async def test_open_page_says_why_the_page_did_not_open(fake: FakeLangflow, status: str, said: str) -> None:
    fake.on("POST", NAVIGATION, _request("pending"))
    fake.on("GET", f"{NAVIGATION}/{REQUEST_ID}", _request(status))
    async with client_scope(fake):
        result = await navigation.open_page("evaluations")

    assert result["status"] == status
    assert said in result["note"]


async def test_open_page_stops_waiting_when_no_tab_answers(fake: FakeLangflow, monkeypatch) -> None:
    monkeypatch.setattr(navigation, "_WAIT_SECONDS", 0)
    fake.on("POST", NAVIGATION, _request("pending"))
    async with client_scope(fake):
        result = await navigation.open_page("settings")

    assert result["status"] == "pending"
    assert "bring a Langflow tab" in result["note"]


async def test_open_page_opens_a_flow_by_id(fake: FakeLangflow) -> None:
    fake.on("POST", NAVIGATION, _request("opened", page="flow"))
    async with client_scope(fake):
        result = await navigation.open_page("flow", flow_id=FLOW_ID.upper())

    assert result == {"destination": "flow", "status": "opened", "flow_id": FLOW_ID}
    assert fake.sent("POST", NAVIGATION)[0].json == {"page": "flow", "flow_id": FLOW_ID}


@pytest.mark.parametrize(
    ("destination", "flow_id", "said"),
    [("flow", "", "needs flow_id"), ("settings", FLOW_ID, "only for destination"), ("flow", "../settings", "UUID")],
)
async def test_open_page_checks_the_flow_id_before_any_request(
    fake: FakeLangflow, destination: str, flow_id: str, said: str
) -> None:
    async with client_scope(fake):
        with pytest.raises(ToolInputError, match=said):
            await navigation.open_page(destination, flow_id=flow_id)

    assert fake.requests == []


async def test_open_page_explains_a_langflow_that_cannot_open_pages(fake: FakeLangflow) -> None:
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match="cannot open pages in the browser"):
            await navigation.open_page("settings")


async def test_open_page_explains_an_older_langflow_that_serves_its_ui(fake: FakeLangflow) -> None:
    # Its UI route answers a POST it does not know with 405, not 404.
    fake.on("POST", NAVIGATION, api_error(405, "Method Not Allowed"))
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match="cannot open pages in the browser"):
            await navigation.open_page("settings")


async def test_open_page_says_when_the_flow_does_not_exist(fake: FakeLangflow) -> None:
    fake.on("POST", NAVIGATION, api_error(404, "Flow not found"))
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match="Flow not found, or not visible") as error:
            await navigation.open_page("flow", flow_id=FLOW_ID)

    assert "cannot open pages" not in str(error.value)


def test_open_page_changes_the_ui_only_and_loads_by_default() -> None:
    from lfx.mcp.tool_meta import TOOL_META

    meta = TOOL_META["open_page"]
    assert meta.toolset == "builder"
    assert not meta.read_only
    assert not meta.destructive
    assert meta.idempotent
