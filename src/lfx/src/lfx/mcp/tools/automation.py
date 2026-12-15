"""Schedule tools: schedule a flow (cron or interval), list a flow's triggers, pause one.

A schedule is a Schedule Trigger node on the canvas, as in the UI: saving the flow
creates a paused trigger, and the tool then arms it. When Langflow refuses the schedule,
the tool removes the node again, so a retry starts clean. Pausing leaves the node in place.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any
from zoneinfo import available_timezones

from pydantic import Field

from lfx.base.triggers.schedule import SCHEDULE_CUSTOM, SCHEDULE_INTERVAL, ScheduleTriggerError, picker_timing
from lfx.log.logger import logger
from lfx.mcp.server import _get_client, _get_flow, _tracked, add_component, configure_component, mcp, remove_component
from lfx.mcp.tool_meta import tool_kwargs
from lfx.mcp.tools._common import ToolCallError, ToolInputError, call_api, require_uuid

_SCHEDULE_NODE = "ScheduleTrigger"
_MAX_LIST = 100


def _timing_params(cron: str, interval_minutes: int | None, timezone: str) -> dict[str, Any]:
    if bool(cron.strip()) == (interval_minutes is not None):
        msg = "Pass exactly one of cron or interval_minutes"
        raise ToolInputError(msg)
    # Exact spelling: a case-insensitive filesystem would load "america/sao_paulo" here
    # while a Linux server refuses it after the node is saved.
    if timezone not in available_timezones():
        msg = f"Unknown timezone: {timezone!r}. Use an IANA name such as 'UTC' or 'America/Sao_Paulo'"
        raise ToolInputError(msg)
    if interval_minutes is not None:
        params = {"schedule_type": SCHEDULE_INTERVAL, "interval_minutes": interval_minutes, "timezone": timezone}
        try:
            picker_timing(params)
        except ScheduleTriggerError as exc:
            raise ToolInputError(str(exc)) from exc
        return params
    from lfx.components.triggers.schedule_trigger import validate_cron_expression

    try:
        expression = validate_cron_expression(str(cron).strip())
    except (ScheduleTriggerError, ValueError) as exc:
        raise ToolInputError(str(exc)) from exc
    return {"schedule_type": SCHEDULE_CUSTOM, "cron_expression": expression, "timezone": timezone}


def _utc(value: Any) -> str | None:
    """Langflow keeps run times in UTC, but some databases return them without the offset."""
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return str(value)
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).isoformat()


def _trigger_summary(trigger: dict[str, Any]) -> dict[str, Any]:
    config = trigger.get("config") or {}
    return {
        "trigger_id": trigger.get("id"),
        "flow_id": trigger.get("flow_id"),
        "flow_name": trigger.get("flow_name"),
        "kind": trigger.get("kind"),
        "state": trigger.get("state"),
        "component_id": trigger.get("node_id"),
        "cron": config.get("cron") or None,
        "crons": config.get("crons") or None,
        "interval_minutes": config.get("interval_minutes"),
        "run_at": config.get("run_at"),
        "timezone": config.get("timezone"),
        "next_run_at": _utc(trigger.get("next_fire_at")) if trigger.get("state") == "active" else None,
        "last_run_at": _utc(trigger.get("last_fired_at")),
        "last_error": trigger.get("last_error"),
    }


@mcp.tool(**tool_kwargs("schedule_flow"))
@_tracked
async def schedule_flow(
    flow_id: str,
    cron: str = "",
    interval_minutes: int | None = None,
    timezone: str = "UTC",
) -> dict[str, Any]:
    """Schedule a flow to run automatically (cron or every N minutes) by adding and arming a Schedule Trigger.

    Pass a 5-field cron expression (e.g. "0 9 * * 1" = Mondays 09:00) or an interval in minutes.
    The flow must not already have a schedule. The trigger shows in Settings > Triggers.

    Args:
        flow_id: The flow UUID.
        cron: 5-field cron expression, evaluated in timezone.
        interval_minutes: Run every N minutes instead of a cron.
        timezone: IANA timezone for the cron (default "UTC").
    """
    flow_id = require_uuid(flow_id, "flow_id")
    params = _timing_params(cron, interval_minutes, timezone)
    flow = await _get_flow(flow_id)
    existing = [
        n.get("id") for n in flow.get("data", {}).get("nodes", []) if n.get("data", {}).get("type") == _SCHEDULE_NODE
    ]
    if existing:
        msg = f"This flow already has a schedule (component {existing[0]}). Pause it, or edit it on the canvas."
        raise ToolInputError(msg)
    node_id = (await add_component(flow_id, _SCHEDULE_NODE))["id"]
    try:
        armed = await _arm_schedule(flow_id, node_id, params)
    except Exception as exc:
        msg = f"{str(exc).rstrip('.')}{await _remove_schedule_node(flow_id, node_id)}"
        raise ToolCallError(msg) from exc
    return _trigger_summary(armed)


async def _arm_schedule(flow_id: str, node_id: str, params: dict[str, Any]) -> dict[str, Any]:
    await configure_component(flow_id, node_id, params=params)
    triggers = await call_api(_get_client().get("/triggers", params={"flow_id": flow_id}))
    trigger = next((t for t in triggers or [] if t.get("node_id") == node_id), None)
    if trigger is None:
        msg = "Langflow created no trigger for the schedule"
        raise ToolCallError(msg)
    if trigger.get("last_error"):
        msg = f"Langflow rejected the schedule: {trigger['last_error']}"
        raise ToolCallError(msg)
    return await call_api(_get_client().post(f"/triggers/{trigger['id']}/enable"))


async def _remove_schedule_node(flow_id: str, node_id: str) -> str:
    """Take the half-made schedule off the canvas; the returned text ends the error message."""
    try:
        await remove_component(flow_id, node_id)
    except Exception as exc:  # noqa: BLE001 - the original error is the one to report
        logger.debug("lfx-mcp: could not remove schedule node %s: %s", node_id, type(exc).__name__)
        return f". The schedule node {node_id} is still on the canvas: remove it before you retry."
    return ". The schedule node was removed, so the flow is unchanged."


@mcp.tool(**tool_kwargs("list_triggers"))
@_tracked
async def list_triggers(flow_id: str = "", limit: Annotated[int, Field(ge=1, le=_MAX_LIST)] = 50) -> dict[str, Any]:
    """List triggers and schedules, newest first, with state and next run time.

    Args:
        flow_id: Only the triggers of this flow. Omit for every flow the user can read.
        limit: How many to return (1-100, default 50).
    """
    params: dict[str, Any] = {"limit": limit}
    if flow_id:
        params["flow_id"] = require_uuid(flow_id, "flow_id")
    triggers = await call_api(_get_client().get("/triggers", params=params))
    return {"triggers": [_trigger_summary(t) for t in triggers or []]}


@mcp.tool(**tool_kwargs("pause_trigger"))
@_tracked
async def pause_trigger(trigger_id: str) -> dict[str, Any]:
    """Pause a trigger or schedule so it stops starting runs. The node stays; resume it in the UI.

    Args:
        trigger_id: The trigger id, from list_triggers or schedule_flow.
    """
    trigger_id = require_uuid(trigger_id, "trigger_id")
    paused = await call_api(_get_client().post(f"/triggers/{trigger_id}/disable"))
    return _trigger_summary(paused)
