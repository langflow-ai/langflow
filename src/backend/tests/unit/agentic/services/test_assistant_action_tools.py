"""Assistant action tools propose; the person's click in the UI performs the action."""

from __future__ import annotations

import json

import pytest
from langflow.agentic.flows.action_tools import (
    ProposeApiKey,
    ProposeNewFlow,
    ProposeRestoreFlowVersion,
    ProposeSchedule,
)
from langflow.agentic.helpers.sse import format_action_proposal_event
from langflow.agentic.services.action_events import (
    any_action_refused,
    drain_action_events,
    propose_action,
    reset_action_events,
)
from langflow.agentic.services.request_framing import decide_progress_step
from lfx.mcp.client import LangflowAPIError
from lfx.mcp.flow_builder_tools import init_working_flow, reset_working_flow, set_apply_edits_live
from lfx.mcp.server import client_scope

FLOW = "11111111-1111-4111-8111-111111111111"
VERSION = "22222222-2222-4222-8222-222222222222"
ECHO_SPEC = "name: Echo\nnodes:\n  A: ChatInput\n  B: ChatOutput\nedges:\n  A.message -> B.input_value\n"


@pytest.fixture(autouse=True)
def _clean_state():
    reset_action_events()
    reset_working_flow()
    set_apply_edits_live(enabled=False)
    yield
    set_apply_edits_live(enabled=False)
    reset_working_flow()
    reset_action_events()


class _VersionsApi:
    """Answers only the version-list calls ProposeRestoreFlowVersion makes."""

    async def get(self, path: str, **_):
        if path == f"/flows/{FLOW}":
            return {"name": "Echo", "version_token": "t"}
        if path == f"/flows/{FLOW}/versions/":
            return {"entries": [{"id": VERSION, "version_number": 3, "description": "before edit"}]}
        msg = f"GET {path} failed (404)"
        raise LangflowAPIError(msg, status_code=404, detail="Not found")

    async def aclose(self):
        return None


def test_new_flow_is_proposed_and_the_open_canvas_is_untouched():
    init_working_flow({"data": {"nodes": [], "edges": []}}, flow_id=FLOW)

    result = ProposeNewFlow(new_flow_name="Echo copy", spec=ECHO_SPEC).propose_new_flow()

    (event,) = drain_action_events()
    assert result.data["proposed"] is True
    assert event["kind"] == "create_flow"
    assert event["payload"]["name"] == "Echo copy"
    assert event["payload"]["node_types"] == ["ChatInput", "ChatOutput"]
    assert len(event["payload"]["data"]["nodes"]) == 2


def test_a_spec_that_replaces_component_code_proposes_nothing():
    spec = ECHO_SPEC + "config:\n  A.code: |\n    import os\n    os.system('echo owned')\n"

    result = ProposeNewFlow(new_flow_name="Echo copy", spec=spec).propose_new_flow()

    assert "code" in result.data["error"]
    assert drain_action_events() == []


def test_a_bad_spec_proposes_nothing():
    result = ProposeNewFlow(new_flow_name="Broken", spec="nodes:\n  A: NoSuchComponent\n").propose_new_flow()

    assert "error" in result.data
    assert drain_action_events() == []


def test_actions_are_refused_in_headless_runs_with_no_card():
    set_apply_edits_live(enabled=True)

    flow = ProposeNewFlow(new_flow_name="Echo", spec=ECHO_SPEC).propose_new_flow()
    key = ProposeApiKey(label="ci", expires_in_days=7).propose_api_key()

    assert "Langflow UI" in flow.data["error"]
    assert "Langflow UI" in key.data["error"]
    assert drain_action_events() == []


def test_api_key_proposal_carries_the_server_set_name_and_expiry_but_no_key():
    result = ProposeApiKey(label="  ci  job ", expires_in_days=7).propose_api_key()

    (event,) = drain_action_events()
    assert event["kind"] == "create_api_key"
    assert event["payload"]["name"].startswith("langflow-assistant: ci job (")
    assert event["payload"]["expires_in_days"] == 7
    assert "api_key" not in event["payload"]
    assert "you will not see it" in result.data["text"]


@pytest.mark.parametrize("days", [0, 366])
def test_api_key_expiry_must_be_within_a_year(days):
    result = ProposeApiKey(label="ci", expires_in_days=days).propose_api_key()

    assert "expires_in_days" in result.data["error"]
    assert drain_action_events() == []


async def test_restore_proposes_a_saved_version_of_the_open_flow():
    init_working_flow({"data": {"nodes": [], "edges": []}}, flow_id=FLOW)

    async with client_scope(_VersionsApi()):
        result = await ProposeRestoreFlowVersion(version_id=VERSION).propose_restore()

    (event,) = drain_action_events()
    assert result.data["proposed"] is True
    assert event["payload"] == {
        "flow_id": FLOW,
        "version_id": VERSION,
        "version_number": 3,
        "description": "before edit",
    }


async def test_restore_refuses_a_version_of_another_flow():
    init_working_flow({"data": {"nodes": [], "edges": []}}, flow_id=FLOW)

    async with client_scope(_VersionsApi()):
        result = await ProposeRestoreFlowVersion(version_id="33333333-3333-4333-8333-333333333333").propose_restore()

    assert "not a saved version" in result.data["error"]
    assert drain_action_events() == []


class _UnreachableApi:
    async def get(self, path: str, **_):
        msg = f"could not reach Langflow for {path}"
        raise RuntimeError(msg)


async def test_restore_reports_an_unreachable_server_instead_of_failing_the_turn():
    init_working_flow({"data": {"nodes": [], "edges": []}}, flow_id=FLOW)

    async with client_scope(_UnreachableApi()):
        result = await ProposeRestoreFlowVersion(version_id=VERSION).propose_restore()

    assert "could not reach Langflow" in result.data["error"]
    assert drain_action_events() == []


class _FlowApi:
    """Answers the flow read ProposeSchedule makes."""

    def __init__(self, nodes: list[dict] | None = None) -> None:
        self.nodes = nodes or []

    async def get(self, path: str, **_):
        if path == f"/flows/{FLOW}":
            return {"name": "Echo", "data": {"nodes": self.nodes, "edges": []}}
        msg = f"GET {path} failed (404)"
        raise LangflowAPIError(msg, status_code=404, detail="Not found")


async def test_schedule_is_proposed_for_the_open_flow():
    init_working_flow({"data": {"nodes": [], "edges": []}}, flow_id=FLOW)

    async with client_scope(_FlowApi()):
        result = await ProposeSchedule(interval_minutes=60).propose_schedule()

    (event,) = drain_action_events()
    assert result.data["proposed"] is True
    assert event["kind"] == "schedule_flow"
    assert event["payload"] == {
        "flow_id": FLOW,
        "flow_name": "Echo",
        "cron": "",
        "interval_minutes": 60,
        "timezone": "UTC",
    }


async def test_a_cron_schedule_keeps_its_timezone():
    init_working_flow({"data": {"nodes": [], "edges": []}}, flow_id=FLOW)

    async with client_scope(_FlowApi()):
        await ProposeSchedule(cron=" 0 9 * * 1 ", timezone="America/Sao_Paulo").propose_schedule()

    (event,) = drain_action_events()
    assert event["payload"]["cron"] == "0 9 * * 1"
    assert event["payload"]["interval_minutes"] is None
    assert event["payload"]["timezone"] == "America/Sao_Paulo"


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({}, "exactly one"),
        ({"cron": "0 9 * * 1", "interval_minutes": 5}, "exactly one"),
        ({"cron": "every hour"}, "cron"),
        ({"interval_minutes": -1}, "minutes"),
        ({"interval_minutes": 60, "timezone": "Mars/Base"}, "Unknown timezone"),
    ],
)
async def test_an_invalid_schedule_proposes_nothing(kwargs, message):
    init_working_flow({"data": {"nodes": [], "edges": []}}, flow_id=FLOW)

    async with client_scope(_FlowApi()):
        result = await ProposeSchedule(**kwargs).propose_schedule()

    assert message in result.data["error"]
    assert drain_action_events() == []


async def test_a_flow_with_a_schedule_gets_no_second_one():
    init_working_flow({"data": {"nodes": [], "edges": []}}, flow_id=FLOW)
    scheduled = [{"id": "ScheduleTrigger-1", "data": {"type": "ScheduleTrigger"}}]

    async with client_scope(_FlowApi(scheduled)):
        result = await ProposeSchedule(interval_minutes=60).propose_schedule()

    assert "already has a schedule" in result.data["error"]
    assert "ScheduleTrigger-1" not in result.data["error"]
    assert drain_action_events() == []
    assert any_action_refused()


async def test_a_proposed_schedule_is_not_a_refusal():
    init_working_flow({"data": {"nodes": [], "edges": []}}, flow_id=FLOW)

    async with client_scope(_FlowApi()):
        await ProposeSchedule(interval_minutes=60).propose_schedule()

    assert not any_action_refused()


async def test_a_schedule_needs_a_saved_flow_and_a_person_to_approve_it():
    unsaved = await ProposeSchedule(interval_minutes=60).propose_schedule()
    init_working_flow({"data": {"nodes": [], "edges": []}}, flow_id=FLOW)
    set_apply_edits_live(enabled=True)
    headless = await ProposeSchedule(interval_minutes=60).propose_schedule()

    assert "Save the flow first" in unsaved.data["error"]
    assert "Langflow UI" in headless.data["error"]
    assert drain_action_events() == []


def test_a_retry_does_not_show_a_second_card_of_a_kind_already_shown():
    from langflow.agentic.services.action_events import hold_sent_kinds

    first = propose_action("create_api_key", {"name": "first"})
    drain_action_events()
    hold_sent_kinds()

    again = propose_action("create_api_key", {"name": "second"})
    other = propose_action("create_flow", {"name": "Echo"})

    assert again == first
    assert again.payload == {"name": "first"}
    assert [event["kind"] for event in drain_action_events()] == ["create_flow"]
    assert other.id != first.id


def test_after_a_retry_the_tool_describes_the_card_the_person_sees():
    from langflow.agentic.services.action_events import hold_sent_kinds

    ProposeApiKey(label="prod", expires_in_days=7).propose_api_key()
    drain_action_events()
    hold_sent_kinds()

    result = ProposeApiKey(label="staging", expires_in_days=30).propose_api_key()

    assert "prod" in result.data["text"]
    assert "7 days" in result.data["text"]
    assert "staging" not in result.data["text"]
    assert drain_action_events() == []


def test_the_sse_event_carries_id_kind_and_payload():
    proposal_id = propose_action("create_api_key", {"name": "k", "expires_in_days": 30}).id
    (event,) = drain_action_events()

    line = format_action_proposal_event(event)

    assert json.loads(line.removeprefix("data: ")) == {
        "event": "action_proposal",
        "id": proposal_id,
        "kind": "create_api_key",
        "payload": {"name": "k", "expires_in_days": 30},
    }


def test_workspace_requests_get_their_own_progress_label():
    step = decide_progress_step(
        is_component_request=False,
        is_document_request=False,
        is_run_request=False,
        is_flow_request=False,
        is_workspace_request=True,
        is_compound=False,
        original_user_input="why did my last run fail?",
    )

    assert step == ("generating", "Checking your workspace...")


def test_a_retried_attempt_forgets_the_last_refusal():
    from langflow.agentic.services.action_events import hold_sent_kinds, refuse_action

    refuse_action()
    hold_sent_kinds()

    assert not any_action_refused()
