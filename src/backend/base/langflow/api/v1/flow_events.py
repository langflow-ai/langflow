from __future__ import annotations

import time
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlmodel import col, select

from langflow.api.utils import CurrentActiveUser, DbSession
from langflow.api.v1.authz_route_dependencies import AuthorizedReadFlow, AuthorizedWriteFlow
from langflow.services.database.models.flow.model import Flow
from langflow.services.deps import get_flow_events_service
from langflow.services.flow_events import FLOW_EVENT_TYPES, FlowEventsService

router = APIRouter(prefix="/flows", tags=["Flow Events"], include_in_schema=False)


class FlowEventResponse(BaseModel):
    type: str
    timestamp: float
    summary: str


class FlowEventsResponse(BaseModel):
    events: list[FlowEventResponse]
    settled: bool


class FlowEventCreate(BaseModel):
    type: FLOW_EVENT_TYPES
    summary: str = Field(default="", max_length=500)


class FinishedFlow(BaseModel):
    id: str
    name: str | None
    finished_at: float


class FinishedFlowsResponse(BaseModel):
    flows: list[FinishedFlow]
    now: float = Field(description="Cursor to pass as the next `since`; it trails the server clock")


@router.get("/events/finished", response_model=FinishedFlowsResponse)
async def get_finished_agent_work(
    current_user: CurrentActiveUser,
    session: DbSession,
    since: Annotated[float | None, Query(description="Server time returned by the previous call")] = None,
    *,
    service: Annotated[FlowEventsService, Depends(get_flow_events_service)],
) -> FinishedFlowsResponse:
    """List the flows where the current user's agent finished its work since the last call."""
    if since is None:
        return FinishedFlowsResponse(flows=[], now=time.time() - service.CURSOR_GRACE_SECONDS)
    finished, now = service.finished_since(str(current_user.id), since)
    if not finished:
        return FinishedFlowsResponse(flows=[], now=now)

    ids = []
    for work in finished:
        try:
            ids.append(UUID(work.flow_id))
        except ValueError:
            continue
    rows = await session.exec(select(Flow.id, Flow.name, Flow.user_id).where(col(Flow.id).in_(ids)))
    # A flow that is gone was rolled back (a failed create); only owned flows are named.
    names = {str(flow_id): name if owner_id == current_user.id else None for flow_id, name, owner_id in rows.all()}
    return FinishedFlowsResponse(
        flows=[
            FinishedFlow(id=w.flow_id, name=names[w.flow_id], finished_at=w.finished_at)
            for w in finished
            if w.flow_id in names
        ],
        now=now,
    )


@router.get("/{flow_id}/events", response_model=FlowEventsResponse)
async def get_flow_events(
    flow: AuthorizedReadFlow,
    since: Annotated[float, Query(description="UTC timestamp to get events after")] = 0.0,
    *,
    service: Annotated[FlowEventsService, Depends(get_flow_events_service)],
) -> FlowEventsResponse:
    events, settled = service.get_since(str(flow.id), since)
    return FlowEventsResponse(
        events=[FlowEventResponse(type=e.type, timestamp=e.timestamp, summary=e.summary) for e in events],
        settled=settled,
    )


@router.post("/{flow_id}/events", response_model=FlowEventResponse, status_code=201)
async def create_flow_event(
    flow: AuthorizedWriteFlow,
    event: FlowEventCreate,
    current_user: CurrentActiveUser,
    *,
    service: Annotated[FlowEventsService, Depends(get_flow_events_service)],
) -> FlowEventResponse:
    """Append an event to a flow's event queue."""
    e = service.append(str(flow.id), event.type, event.summary, user_id=str(current_user.id))
    return FlowEventResponse(type=e.type, timestamp=e.timestamp, summary=e.summary)
