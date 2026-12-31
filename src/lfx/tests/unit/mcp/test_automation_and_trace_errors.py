"""Schedule races and unknown-id errors in the schedule, trigger and trace tools."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import pytest
from lfx.mcp.server import client_scope
from lfx.mcp.tools._common import ToolCallError

from tests.unit.mcp.fake_langflow import FakeLangflow, Request, api_error

if TYPE_CHECKING:
    from collections.abc import Callable

FLOW = "11111111-1111-4111-8111-111111111111"
TRACE = "44444444-4444-4444-8444-444444444444"
OUR_TRIGGER = "77777777-7777-4777-8777-777777777777"
OTHER_TRIGGER = "88888888-8888-4888-8888-888888888888"
OURS = "ScheduleTrigger-ours1"
OTHER = "ScheduleTrigger-other"


@dataclass
class Canvas:
    """The saved flow and its trigger rows, as the canvas tools and Langflow would change them."""

    nodes: list[str] = field(default_factory=list)
    triggers: list[dict[str, Any]] = field(default_factory=list)
    before_configure: Callable[[], None] | None = None
    on_enable: Callable[[], None] | None = None
    removal_fails: bool = False

    def flow(self, _: Request) -> dict[str, Any]:
        nodes = [{"id": n, "data": {"id": n, "type": "ScheduleTrigger"}} for n in self.nodes]
        return {"id": FLOW, "data": {"nodes": nodes, "edges": []}}

    def list_triggers(self, _: Request) -> list[dict[str, Any]]:
        return list(self.triggers)

    def delete_trigger(self, request: Request) -> None:
        trigger_id = request.path.rsplit("/", 1)[-1]
        self.triggers = [t for t in self.triggers if t["id"] != trigger_id]

    def enable(self, _: Request) -> dict[str, Any]:
        if self.on_enable:
            self.on_enable()
        return {"id": OUR_TRIGGER, "node_id": OURS, "state": "active", "config": {"interval_minutes": 15}}


@pytest.fixture
def canvas(monkeypatch: pytest.MonkeyPatch) -> Canvas:
    """Stand in for the canvas tools: a removed node is gone, a missing one cannot be configured or removed."""
    state = Canvas()

    async def add_component(flow_id: str, component_type: str) -> dict[str, str]:
        del flow_id, component_type
        state.nodes.append(OURS)
        state.triggers.append({"id": OUR_TRIGGER, "node_id": OURS, "state": "pending"})
        return {"id": OURS}

    async def configure_component(flow_id: str, component_id: str, params: dict[str, Any]) -> dict[str, Any]:
        del flow_id, params
        if state.before_configure:
            state.before_configure()
        if component_id not in state.nodes:
            msg = f"Component not found: {component_id}"
            raise ValueError(msg)
        return {}

    async def remove_component(flow_id: str, component_id: str) -> dict[str, str]:
        del flow_id
        if state.removal_fails:
            msg = "PATCH failed"
            raise RuntimeError(msg)
        if component_id not in state.nodes:
            msg = f"Component not found: {component_id}"
            raise ValueError(msg)
        state.nodes.remove(component_id)
        return {"removed": component_id}

    monkeypatch.setattr("lfx.mcp.tools.automation.add_component", add_component)
    monkeypatch.setattr("lfx.mcp.tools.automation.configure_component", configure_component)
    monkeypatch.setattr("lfx.mcp.tools.automation.remove_component", remove_component)
    return state


def _fake(canvas: Canvas) -> FakeLangflow:
    fake = FakeLangflow()
    fake.on("GET", f"/flows/{FLOW}", canvas.flow)
    fake.on("GET", "/triggers", canvas.list_triggers)
    fake.on("POST", f"/triggers/{OUR_TRIGGER}/enable", canvas.enable)
    fake.on("DELETE", f"/triggers/{OUR_TRIGGER}", canvas.delete_trigger)
    return fake


def _another_schedule_replaces_ours(canvas: Canvas) -> None:
    """The other call saved a flow it read before this call's node existed."""
    canvas.nodes = [OTHER]
    canvas.triggers.append({"id": OTHER_TRIGGER, "node_id": OTHER, "state": "active"})


async def test_a_node_dropped_by_another_edit_is_reported_and_its_trigger_deleted(canvas: Canvas) -> None:
    from lfx.mcp.tools.automation import schedule_flow

    canvas.before_configure = lambda: _another_schedule_replaces_ours(canvas)
    fake = _fake(canvas)
    async with client_scope(fake):
        with pytest.raises(ToolCallError) as raised:
            await schedule_flow(FLOW, interval_minutes=15)

    message = str(raised.value)
    assert "still on the canvas" not in message
    assert "Another edit" in message
    assert "nothing of this call remains" in message
    assert canvas.nodes == [OTHER]
    assert [t["id"] for t in canvas.triggers] == [OTHER_TRIGGER]


async def test_a_node_still_on_the_canvas_is_removed_and_its_trigger_deleted(canvas: Canvas) -> None:
    from lfx.mcp.tools.automation import schedule_flow

    fake = _fake(canvas)
    fake.on("POST", f"/triggers/{OUR_TRIGGER}/enable", api_error(409, "Trigger is not ready"))
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match=r"not ready.*removed, so the flow is unchanged") as raised:
            await schedule_flow(FLOW, interval_minutes=15)

    assert canvas.nodes == []
    assert canvas.triggers == []
    assert len(fake.sent("DELETE", f"/triggers/{OUR_TRIGGER}")) == 1
    assert "Triggers" not in str(raised.value)


async def test_a_failed_trigger_delete_does_not_hide_the_original_error(canvas: Canvas) -> None:
    from lfx.mcp.tools.automation import schedule_flow

    fake = _fake(canvas)
    fake.on("GET", "/triggers", [{"id": OUR_TRIGGER, "node_id": OURS, "last_error": "cron rejected"}])
    fake.on("DELETE", f"/triggers/{OUR_TRIGGER}", api_error(500, "database is locked"))
    async with client_scope(fake):
        with pytest.raises(ToolCallError) as raised:
            await schedule_flow(FLOW, cron="0 9 * * 1")

    message = str(raised.value)
    assert message.startswith("Langflow rejected the schedule: cron rejected")
    assert "may still be listed in Settings > Triggers" in message
    assert "database is locked" not in message
    assert canvas.nodes == []


async def test_a_trigger_already_gone_counts_as_deleted(canvas: Canvas) -> None:
    from lfx.mcp.tools.automation import schedule_flow

    fake = _fake(canvas)
    fake.on("POST", f"/triggers/{OUR_TRIGGER}/enable", api_error(409, "Trigger is not ready"))
    fake.on("DELETE", f"/triggers/{OUR_TRIGGER}", api_error(404, "Trigger not found"))
    async with client_scope(fake):
        with pytest.raises(ToolCallError) as raised:
            await schedule_flow(FLOW, interval_minutes=15)

    assert str(raised.value).endswith("removed, so the flow is unchanged.")


async def test_a_node_that_cannot_be_removed_still_loses_its_trigger(canvas: Canvas) -> None:
    from lfx.mcp.tools.automation import schedule_flow

    canvas.removal_fails = True
    fake = _fake(canvas)
    fake.on("POST", f"/triggers/{OUR_TRIGGER}/enable", api_error(409, "Trigger is not ready"))
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match=f"{OURS} is still on the canvas"):
            await schedule_flow(FLOW, interval_minutes=15)

    assert canvas.nodes == [OURS]
    assert canvas.triggers == []


async def test_a_second_schedule_saved_at_the_same_time_is_reported(canvas: Canvas) -> None:
    from lfx.mcp.tools.automation import schedule_flow

    canvas.on_enable = lambda: canvas.nodes.append(OTHER)
    async with client_scope(_fake(canvas)):
        result = await schedule_flow(FLOW, interval_minutes=15)

    assert result["state"] == "active"
    assert OTHER in result.get("warning", "")


async def test_a_node_dropped_right_after_arming_is_reported(canvas: Canvas) -> None:
    from lfx.mcp.tools.automation import schedule_flow

    canvas.on_enable = lambda: _another_schedule_replaces_ours(canvas)
    async with client_scope(_fake(canvas)):
        result = await schedule_flow(FLOW, interval_minutes=15)

    assert "dropped this schedule's node" in result.get("warning", "")


async def test_a_clean_schedule_has_no_warning(canvas: Canvas) -> None:
    from lfx.mcp.tools.automation import schedule_flow

    async with client_scope(_fake(canvas)):
        result = await schedule_flow(FLOW, interval_minutes=15)

    assert result["state"] == "active"
    assert "warning" not in result


async def test_scheduling_an_unknown_flow_says_the_flow_was_not_found(canvas: Canvas) -> None:
    from lfx.mcp.tools.automation import schedule_flow

    fake = FakeLangflow()
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match=r"^Flow not found, or not visible to this user"):
            await schedule_flow(FLOW, interval_minutes=15)

    assert canvas.nodes == []


async def test_listing_the_triggers_of_an_unknown_flow_says_the_flow_was_not_found() -> None:
    from lfx.mcp.tools.automation import list_triggers

    fake = FakeLangflow().on("GET", "/triggers", api_error(404, "Trigger not found"))
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match=r"^Flow not found, or not visible to this user"):
            await list_triggers(flow_id=FLOW)


async def test_listing_every_trigger_keeps_the_generic_not_found() -> None:
    from lfx.mcp.tools.automation import list_triggers

    fake = FakeLangflow().on("GET", "/triggers", api_error(404, "Not Found"))
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match=r"^Not found, or not visible to this user"):
            await list_triggers()


async def test_the_trace_of_an_unknown_flow_says_the_flow_was_not_found() -> None:
    from lfx.mcp.tools.traces import get_flow_trace

    fake = FakeLangflow().on("GET", "/monitor/traces", {"traces": []})
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match=r"^Flow not found, or not visible to this user") as raised:
            await get_flow_trace(FLOW)

    assert "no recorded runs" not in str(raised.value)


async def test_an_existing_flow_without_runs_still_says_it_has_none() -> None:
    from lfx.mcp.tools.traces import get_flow_trace

    fake = FakeLangflow().on("GET", "/monitor/traces", {"traces": []}).on("GET", f"/flows/{FLOW}", {"id": FLOW})
    async with client_scope(fake):
        with pytest.raises(ToolCallError, match="This flow has no recorded runs yet"):
            await get_flow_trace(FLOW)


async def test_a_flow_with_runs_is_not_looked_up() -> None:
    from lfx.mcp.tools.traces import get_flow_trace

    fake = FakeLangflow()
    fake.on("GET", "/monitor/traces", {"traces": [{"id": TRACE, "name": f"Echo - {FLOW}"}]})
    fake.on("GET", f"/monitor/traces/{TRACE}", {"id": TRACE, "flowId": FLOW, "status": "ok", "spans": []})
    async with client_scope(fake):
        result = await get_flow_trace(FLOW)

    assert result["trace_id"] == TRACE
    assert fake.sent("GET", f"/flows/{FLOW}") == []
