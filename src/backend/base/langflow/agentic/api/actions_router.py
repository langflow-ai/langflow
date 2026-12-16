"""Actions the person approved in an Assistant card that the server performs.

The schedule card runs the MCP server's own ``schedule_flow`` with the person's
credentials, in loopback like the MCP HTTP mount: the REST guards decide what
the person may change, and the MCP and the Assistant share one implementation.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from lfx.mcp.client import LangflowAPIError
from lfx.mcp.tools._common import ToolCallError, ToolInputError
from pydantic import BaseModel, Field

from langflow.agentic.api.router import _workspace_client
from langflow.services.auth.utils import get_current_active_user

router = APIRouter(
    prefix="/agentic/actions",
    tags=["Agentic"],
    include_in_schema=False,
    dependencies=[Depends(get_current_active_user)],
)

_MAX_CRON = 200
_MAX_TIMEZONE = 64
_CLIENT_ERRORS = range(400, 500)


class ScheduleFlowRequest(BaseModel):
    flow_id: UUID
    cron: str = Field(default="", max_length=_MAX_CRON)
    interval_minutes: int | None = None
    timezone: str = Field(default="UTC", max_length=_MAX_TIMEZONE)


def _api_status(exc: BaseException) -> int:
    """The REST status behind a tool error, or 409 when Langflow refused the schedule itself."""
    cause = exc.__cause__
    while cause is not None:
        if isinstance(cause, LangflowAPIError) and cause.status_code in _CLIENT_ERRORS:
            return cause.status_code
        cause = cause.__cause__
    return 409


@router.post("/schedule")
async def schedule_flow_action(body: ScheduleFlowRequest, request: Request) -> dict[str, Any]:
    from lfx.mcp.tools.automation import schedule_flow

    try:
        # The person clicked this in the Assistant: the canvas must not show an outside agent at work.
        async with _workspace_client(request, post_events=False):
            return await schedule_flow(
                str(body.flow_id), cron=body.cron, interval_minutes=body.interval_minutes, timezone=body.timezone
            )
    except ToolInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ToolCallError as exc:
        raise HTTPException(status_code=_api_status(exc), detail=str(exc)) from exc
