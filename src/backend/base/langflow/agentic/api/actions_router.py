"""Actions the person approved in an Assistant card that the server performs.

The schedule card runs the MCP server's own ``schedule_flow`` with the person's
credentials, in loopback like the MCP HTTP mount: the REST guards decide what
the person may change, and the MCP and the Assistant share one implementation.
"""

from __future__ import annotations

from http import HTTPStatus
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
# The UI treats 401 and 403 as a lost session and renews it, so a refusal from the REST API is shown as not found.
_SESSION_STATUSES = frozenset({401, 403})
_SERVER_ERROR = 500


class ScheduleFlowRequest(BaseModel):
    flow_id: UUID
    cron: str = Field(default="", max_length=_MAX_CRON)
    interval_minutes: int | None = None
    timezone: str = Field(default="UTC", max_length=_MAX_TIMEZONE)


def _status_for(exc: LangflowAPIError) -> int:
    """The status to answer for a REST failure behind the schedule."""
    if exc.status_code in _SESSION_STATUSES:
        return 404
    if exc.status_code >= _SERVER_ERROR:
        return 502
    return exc.status_code


def _api_failure(exc: BaseException) -> LangflowAPIError | None:
    cause: BaseException | None = exc
    while cause is not None and not isinstance(cause, LangflowAPIError):
        cause = cause.__cause__
    return cause


def _failure(status: int, code: str, exc: BaseException) -> HTTPException:
    """``code`` lets the card show its own words; ``message`` keeps the detail for logs and API clients."""
    return HTTPException(status_code=status, detail={"code": code, "message": str(exc)})


@router.post("/schedule")
async def schedule_flow_action(body: ScheduleFlowRequest, request: Request) -> dict[str, Any]:
    from lfx.mcp.tools.automation import ScheduleExistsError, schedule_flow

    try:
        # The person clicked this in the Assistant: the canvas must not show an outside agent at work.
        async with _workspace_client(request, post_events=False):
            return await schedule_flow(
                str(body.flow_id), cron=body.cron, interval_minutes=body.interval_minutes, timezone=body.timezone
            )
    except ScheduleExistsError as exc:
        raise _failure(400, "already_scheduled", exc) from exc
    except ToolInputError as exc:
        raise _failure(400, "invalid_schedule", exc) from exc
    except ToolCallError as exc:
        api = _api_failure(exc)
        status = _status_for(api) if api else 409
        raise _failure(status, "not_found" if status == HTTPStatus.NOT_FOUND else "schedule_failed", exc) from exc
    except (RuntimeError, ValueError) as exc:
        # Raised outside schedule_flow's own handling, for example while loading the component list.
        raise _failure(502, "schedule_failed", exc) from exc
