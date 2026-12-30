from __future__ import annotations

import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, model_validator
from sqlmodel import col, select
from starlette.concurrency import run_in_threadpool

from langflow.api.utils import CurrentActiveUser, DbSession
from langflow.api.v1.authz_route_dependencies import AuthorizedReadFlow, AuthorizedWriteFlow
from langflow.services.database.models.flow.model import Flow
from langflow.services.deps import get_flow_events_service
from langflow.services.flow_events import (
    FLOW_EVENT_TYPES,
    NAVIGATION_OUTCOMES,
    NAVIGATION_PAGES,
    BaseFlowEventsService,
    NavigationRequest,
)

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


class OpenFlowResponse(BaseModel):
    id: str
    name: str | None
    on_screen: bool = Field(description="The tab showing this flow was in view at its last poll")
    seen_seconds_ago: float


class OpenFlowsResponse(BaseModel):
    flows: list[OpenFlowResponse]


@router.get("/events/open", response_model=OpenFlowsResponse)
async def get_open_flows(
    current_user: CurrentActiveUser,
    session: DbSession,
    *,
    service: Annotated[BaseFlowEventsService, Depends(get_flow_events_service)],
) -> OpenFlowsResponse:
    """List the flows the current user has open in the UI, the one in view first."""
    open_flows = await run_in_threadpool(service.open_flows, str(current_user.id))
    ids = []
    for flow in open_flows:
        try:
            ids.append(UUID(flow.flow_id))
        except ValueError:
            continue
    if not ids:
        return OpenFlowsResponse(flows=[])
    rows = await session.exec(select(Flow.id, Flow.name, Flow.user_id).where(col(Flow.id).in_(ids)))
    # Access to a shared flow can end while its tab is still listed; only owned flows are named.
    names = {str(flow_id): name if owner_id == current_user.id else None for flow_id, name, owner_id in rows.all()}
    now = time.time()
    return OpenFlowsResponse(
        flows=[
            OpenFlowResponse(
                id=flow.flow_id,
                name=names[flow.flow_id],
                on_screen=flow.on_screen,
                seen_seconds_ago=round(max(now - flow.seen_at, 0.0), 1),
            )
            for flow in open_flows
            if flow.flow_id in names
        ]
    )


class FinishedFlowsResponse(BaseModel):
    flows: list[FinishedFlow]
    now: float = Field(description="Cursor to pass as the next `since`; it trails the server clock")


@router.get("/events/finished", response_model=FinishedFlowsResponse)
async def get_finished_agent_work(
    current_user: CurrentActiveUser,
    session: DbSession,
    since: Annotated[float | None, Query(description="Server time returned by the previous call")] = None,
    *,
    service: Annotated[BaseFlowEventsService, Depends(get_flow_events_service)],
) -> FinishedFlowsResponse:
    """List the flows where the current user's agent finished its work since the last call."""
    if since is None:
        return FinishedFlowsResponse(flows=[], now=time.time() - service.CURSOR_GRACE_SECONDS)
    finished, now = await run_in_threadpool(service.finished_since, str(current_user.id), since)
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


class NavigationCreate(BaseModel):
    page: NAVIGATION_PAGES
    flow_id: UUID | None = None

    @model_validator(mode="after")
    def _only_the_flow_page_names_a_flow(self) -> NavigationCreate:
        if (self.page == "flow") != (self.flow_id is not None):
            msg = 'flow_id is required for the "flow" page and only for it'
            raise ValueError(msg)
        return self


class NavigationResponse(BaseModel):
    id: str
    page: str
    flow_id: str | None
    status: Literal["pending", "opened", "unavailable", "expired"]


class PendingNavigationResponse(BaseModel):
    requests: list[NavigationResponse]


class NavigationClaim(BaseModel):
    outcome: NAVIGATION_OUTCOMES


def _navigation_response(request: NavigationRequest) -> NavigationResponse:
    return NavigationResponse(
        id=request.id, page=request.page, flow_id=request.flow_id, status=request.status(time.time())
    )


@router.post("/events/navigation", response_model=NavigationResponse, status_code=status.HTTP_201_CREATED)
async def request_navigation(
    body: NavigationCreate,
    current_user: CurrentActiveUser,
    session: DbSession,
    *,
    service: Annotated[BaseFlowEventsService, Depends(get_flow_events_service)],
) -> NavigationResponse:
    """Ask the current user's browser to open a Langflow page."""
    flow_id = None
    if body.flow_id is not None:
        owned = await session.exec(
            select(Flow.id).where(col(Flow.id) == body.flow_id, col(Flow.user_id) == current_user.id)
        )
        if owned.first() is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Flow not found")
        flow_id = str(body.flow_id)
    request = await run_in_threadpool(service.request_navigation, str(current_user.id), body.page, flow_id)
    return _navigation_response(request)


@router.get("/events/navigation", response_model=PendingNavigationResponse)
async def get_pending_navigation(
    current_user: CurrentActiveUser,
    *,
    service: Annotated[BaseFlowEventsService, Depends(get_flow_events_service)],
) -> PendingNavigationResponse:
    """List the current user's requests no tab has taken yet."""
    pending = await run_in_threadpool(service.pending_navigation, str(current_user.id))
    return PendingNavigationResponse(requests=[_navigation_response(request) for request in pending])


@router.get("/events/navigation/{request_id}", response_model=NavigationResponse)
async def get_navigation(
    request_id: UUID,
    current_user: CurrentActiveUser,
    *,
    service: Annotated[BaseFlowEventsService, Depends(get_flow_events_service)],
) -> NavigationResponse:
    """Say whether a tab opened the page, could not open it, or never took the request."""
    request = await run_in_threadpool(service.get_navigation, str(current_user.id), str(request_id))
    if request is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Navigation request not found")
    return _navigation_response(request)


@router.post("/events/navigation/{request_id}/claim", response_model=NavigationResponse)
async def claim_navigation(
    request_id: UUID,
    claim: NavigationClaim,
    current_user: CurrentActiveUser,
    *,
    service: Annotated[BaseFlowEventsService, Depends(get_flow_events_service)],
) -> NavigationResponse:
    """Take a request for the tab in view; only the first tab gets it."""
    user_id = str(current_user.id)
    request = await run_in_threadpool(service.claim_navigation, user_id, str(request_id), claim.outcome)
    if request is not None:
        return _navigation_response(request)
    if await run_in_threadpool(service.get_navigation, user_id, str(request_id)) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Navigation request not found")
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT, detail="Another tab already took this request, or it expired"
    )


@router.get("/{flow_id}/events", response_model=FlowEventsResponse)
async def get_flow_events(
    flow: AuthorizedReadFlow,
    current_user: CurrentActiveUser,
    since: Annotated[float, Query(description="UTC timestamp to get events after")] = 0.0,
    *,
    visible: Annotated[bool, Query(description="The polling tab is in view")] = False,
    service: Annotated[BaseFlowEventsService, Depends(get_flow_events_service)],
) -> FlowEventsResponse:
    # The flow page is the only poller, so a poll means the flow is open in a tab.
    await run_in_threadpool(service.mark_viewed, str(current_user.id), str(flow.id), on_screen=visible)
    events, settled = await run_in_threadpool(service.get_since, str(flow.id), since)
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
    service: Annotated[BaseFlowEventsService, Depends(get_flow_events_service)],
) -> FlowEventResponse:
    """Append an event to a flow's event queue."""
    e = await run_in_threadpool(service.append, str(flow.id), event.type, event.summary, user_id=str(current_user.id))
    return FlowEventResponse(type=e.type, timestamp=e.timestamp, summary=e.summary)
