"""Schedule tools: schedule a flow, list triggers, pause one."""

from __future__ import annotations

from typing import Any

import pytest
from lfx.base.triggers.schedule import SCHEDULE_CUSTOM, SCHEDULE_INTERVAL
from lfx.mcp.server import client_scope
from lfx.mcp.tools._common import ToolCallError, ToolInputError

from tests.unit.mcp.fake_langflow import FakeLangflow, api_error

FLOW = "11111111-1111-4111-8111-111111111111"
TRIGGER = "77777777-7777-4777-8777-777777777777"


@pytest.fixture
def scheduled(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Stand in for the canvas tools so the test sees the parameters the schedule node receives."""
    calls: dict[str, Any] = {}

    async def add_component(flow_id: str, component_type: str) -> dict[str, str]:
        calls["added"] = (flow_id, component_type)
        return {"id": "ScheduleTrigger-1"}

    async def configure_component(flow_id: str, component_id: str, params: dict[str, Any]) -> dict[str, Any]:
        calls["configured"] = (flow_id, component_id, params)
        return {}

    async def remove_component(flow_id: str, component_id: str) -> dict[str, str]:
        if calls.get("remove_fails"):
            msg = "PATCH failed"
            raise RuntimeError(msg)
        calls["removed"] = (flow_id, component_id)
        return {"removed": component_id}

    monkeypatch.setattr("lfx.mcp.tools.automation.add_component", add_component)
    monkeypatch.setattr("lfx.mcp.tools.automation.configure_component", configure_component)
    monkeypatch.setattr("lfx.mcp.tools.automation.remove_component", remove_component)
    return calls


def _fake(*, nodes: list[dict] | None = None, trigger: dict | None = None) -> FakeLangflow:
    """The first flow read is before the schedule node is added; later reads hold it, as on the server."""
    reads = {"count": 0}
    added = {"id": "ScheduleTrigger-1", "data": {"id": "ScheduleTrigger-1", "type": "ScheduleTrigger"}}

    def flow(_request: object) -> dict:
        reads["count"] += 1
        held = [*(nodes or []), *([added] if reads["count"] > 1 else [])]
        return {"id": FLOW, "data": {"nodes": held, "edges": []}}

    fake = FakeLangflow()
    fake.on("GET", f"/flows/{FLOW}", flow)
    fake.on("GET", "/triggers", [trigger] if trigger else [])
    fake.on("POST", f"/triggers/{TRIGGER}/enable", {**(trigger or {}), "state": "active"})
    return fake


async def test_interval_schedule_adds_the_node_and_arms_its_trigger(scheduled: dict[str, Any]) -> None:
    from lfx.mcp.tools.automation import schedule_flow

    fake = _fake(trigger={"id": TRIGGER, "node_id": "ScheduleTrigger-1", "config": {"interval_minutes": 15}})
    async with client_scope(fake):
        result = await schedule_flow(FLOW, interval_minutes=15)

    assert scheduled["configured"][2] == {
        "schedule_type": SCHEDULE_INTERVAL,
        "interval_minutes": 15,
        "timezone": "UTC",
    }
    assert result["state"] == "active"
    assert result["interval_minutes"] == 15
    assert "warning" not in result


@pytest.mark.usefixtures("scheduled")
async def test_the_schedule_node_goes_left_of_the_flow_it_starts() -> None:
    from lfx.mcp.tools.automation import schedule_flow

    nodes = [
        {"id": "ChatInput-1", "position": {"x": 0, "y": 0}, "data": {"type": "ChatInput"}},
        {"id": "ChatOutput-1", "position": {"x": 480, "y": -120}, "data": {"type": "ChatOutput"}},
    ]
    fake = _fake(nodes=nodes, trigger={"id": TRIGGER, "node_id": "ScheduleTrigger-1", "config": {}})
    fake.on("PATCH", f"/flows/{FLOW}", lambda request: request.json)
    async with client_scope(fake):
        result = await schedule_flow(FLOW, interval_minutes=15)

    (moved,) = fake.sent("PATCH", f"/flows/{FLOW}")
    positions = {n["id"]: n.get("position") for n in moved.json["data"]["nodes"]}
    assert positions["ScheduleTrigger-1"] == {"x": -480, "y": -120}
    assert positions["ChatInput-1"] == {"x": 0, "y": 0}
    assert result["state"] == "active"


async def test_a_schedule_still_runs_when_its_node_cannot_be_moved(scheduled: dict[str, Any]) -> None:
    from lfx.mcp.tools.automation import schedule_flow

    nodes = [{"id": "ChatInput-1", "position": {"x": 0, "y": 0}, "data": {"type": "ChatInput"}}]
    fake = _fake(nodes=nodes, trigger={"id": TRIGGER, "node_id": "ScheduleTrigger-1", "config": {}})
    fake.on("PATCH", f"/flows/{FLOW}", api_error(409, "flow_version_conflict"))
    async with client_scope(fake):
        result = await schedule_flow(FLOW, interval_minutes=15)

    assert result["state"] == "active"
    assert "removed" not in scheduled


async def test_cron_schedule_uses_the_custom_type(scheduled: dict[str, Any]) -> None:
    from lfx.mcp.tools.automation import schedule_flow

    fake = _fake(trigger={"id": TRIGGER, "node_id": "ScheduleTrigger-1", "config": {"cron": "0 9 * * 1"}})
    async with client_scope(fake):
        await schedule_flow(FLOW, cron=" 0 9 * * 1 ", timezone="America/Sao_Paulo")

    assert scheduled["configured"][2] == {
        "schedule_type": SCHEDULE_CUSTOM,
        "cron_expression": "0 9 * * 1",
        "timezone": "America/Sao_Paulo",
    }


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({}, "exactly one"),
        ({"cron": "0 9 * * 1", "interval_minutes": 5}, "exactly one"),
        ({"cron": "every monday"}, "5 fields"),
        ({"interval_minutes": 0}, "whole number of minutes"),
        ({"cron": "0 9 * * 1", "timezone": "Mars/Base"}, "Unknown timezone"),
        ({"cron": "0 9 * * 1", "timezone": "america/sao_paulo"}, "Unknown timezone"),
    ],
)
async def test_invalid_schedules_never_touch_the_flow(scheduled: dict[str, Any], kwargs: dict, message: str) -> None:
    from lfx.mcp.tools.automation import schedule_flow

    fake = _fake()
    async with client_scope(fake):
        with pytest.raises(ToolInputError, match=message):
            await schedule_flow(FLOW, **kwargs)

    assert "added" not in scheduled
    assert fake.requests == []


async def test_a_second_schedule_is_refused(scheduled: dict[str, Any]) -> None:
    from lfx.mcp.tools.automation import schedule_flow

    fake = _fake(nodes=[{"id": "ScheduleTrigger-0", "data": {"type": "ScheduleTrigger"}}])
    async with client_scope(fake):
        with pytest.raises(ToolInputError, match="already has a schedule"):
            await schedule_flow(FLOW, interval_minutes=5)

    assert "added" not in scheduled


async def test_a_rejected_schedule_is_reported_and_never_armed(scheduled: dict[str, Any]) -> None:
    from lfx.mcp.tools.automation import schedule_flow

    fake = _fake(trigger={"id": TRIGGER, "node_id": "ScheduleTrigger-1", "last_error": "cron rejected."})
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match="cron rejected") as raised:
            await schedule_flow(FLOW, cron="0 9 * * 1")

    assert fake.sent("POST", f"/triggers/{TRIGGER}/enable") == []
    assert scheduled["removed"] == (FLOW, "ScheduleTrigger-1")
    assert ".." not in str(raised.value)


@pytest.mark.parametrize("code", ["invalid_cron", "cron_never_matches", "unknown_timezone", "timezone_required"])
async def test_a_timing_langflow_cannot_run_is_an_input_error(scheduled: dict[str, Any], code: str) -> None:
    # Only the server validates a cron's values: '99 99 * * *' has five fields, so it passes here.
    from lfx.mcp.tools.automation import schedule_flow

    trigger = {"id": TRIGGER, "node_id": "ScheduleTrigger-1", "last_error": "Invalid cron.", "last_error_code": code}
    fake = _fake(trigger=trigger)
    async with client_scope(fake):
        with pytest.raises(ToolInputError, match="Invalid cron"):
            await schedule_flow(FLOW, cron="99 99 * * *")

    assert fake.sent("POST", f"/triggers/{TRIGGER}/enable") == []
    assert scheduled["removed"] == (FLOW, "ScheduleTrigger-1")


async def test_a_failed_schedule_removes_its_node_so_a_retry_works(scheduled: dict[str, Any]) -> None:
    from lfx.mcp.tools.automation import schedule_flow

    fake = _fake(trigger={"id": TRIGGER, "node_id": "ScheduleTrigger-1", "config": {"cron": "0 9 * * 1"}})
    fake.on("POST", f"/triggers/{TRIGGER}/enable", api_error(409, "Trigger is not ready"))
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match=r"not ready.*removed"):
            await schedule_flow(FLOW, cron="0 9 * * 1")

    assert scheduled["removed"] == (FLOW, "ScheduleTrigger-1")


async def test_a_schedule_that_langflow_never_registers_is_removed(scheduled: dict[str, Any]) -> None:
    from lfx.mcp.tools.automation import schedule_flow

    fake = _fake()
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match="created no trigger"):
            await schedule_flow(FLOW, interval_minutes=5)

    assert scheduled["removed"] == (FLOW, "ScheduleTrigger-1")


async def test_the_error_says_when_the_node_could_not_be_removed(scheduled: dict[str, Any]) -> None:
    from lfx.mcp.tools.automation import schedule_flow

    scheduled["remove_fails"] = True
    fake = _fake(trigger={"id": TRIGGER, "node_id": "ScheduleTrigger-1", "last_error": "cron rejected"})
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match="ScheduleTrigger-1 is still on the canvas"):
            await schedule_flow(FLOW, cron="0 9 * * 1")


async def test_list_triggers_filters_by_flow() -> None:
    from lfx.mcp.tools.automation import list_triggers

    fake = _fake(trigger={"id": TRIGGER, "flow_id": FLOW, "state": "paused", "config": {"cron": "0 9 * * 1"}})
    async with client_scope(fake):
        result = await list_triggers(flow_id=FLOW, limit=10)

    assert fake.sent("GET", "/triggers")[0].params == {"limit": 10, "flow_id": FLOW}
    assert result["triggers"][0]["cron"] == "0 9 * * 1"


@pytest.mark.parametrize(
    ("config", "field", "expected"),
    [
        ({"crons": ["0 9 * * 1-5", "0 17 * * 1-5"]}, "crons", ["0 9 * * 1-5", "0 17 * * 1-5"]),
        ({"run_at": "2027-01-04T09:00"}, "run_at", "2027-01-04T09:00"),
    ],
)
async def test_list_triggers_shows_every_kind_of_timing(config: dict, field: str, expected: object) -> None:
    from lfx.mcp.tools.automation import list_triggers

    fake = _fake(trigger={"id": TRIGGER, "flow_id": FLOW, "state": "active", "config": config})
    async with client_scope(fake):
        result = await list_triggers()

    assert result["triggers"][0][field] == expected


async def test_run_times_say_they_are_utc_and_a_paused_trigger_has_no_next_run() -> None:
    from lfx.mcp.tools.automation import list_triggers

    active = {"id": TRIGGER, "state": "active", "next_fire_at": "2026-12-16T12:00:00", "last_fired_at": None}
    paused = {"id": "t2", "state": "paused", "next_fire_at": "2026-12-16T12:00:00Z"}
    fake = FakeLangflow().on("GET", "/triggers", [active, paused])
    async with client_scope(fake):
        result = await list_triggers()

    first, second = result["triggers"]
    assert first["next_run_at"] == "2026-12-16T12:00:00+00:00"
    assert first["last_run_at"] is None
    assert second["next_run_at"] is None


async def test_pause_trigger_disables_it() -> None:
    from lfx.mcp.tools.automation import pause_trigger

    fake = FakeLangflow().on("POST", f"/triggers/{TRIGGER}/disable", {"id": TRIGGER, "state": "paused"})
    async with client_scope(fake):
        result = await pause_trigger(TRIGGER)

    assert result["state"] == "paused"
