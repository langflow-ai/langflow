"""Scheduled runs: run a flow on a cron, optionally sending it a message.

A thin, user-facing facade over ``schedule`` triggers. The trigger service,
ledger and dispatcher stay authoritative (validation, dedupe, retries, run
history); this router only flattens them into the shape a person (or the MCP
toolkit) thinks in: *which flow, when, what to say to it, on or off*.

Unlike ``/triggers`` (which lists per flow), ``GET /schedules`` lists every
schedule across the caller's own flows, which is what a "Scheduled" page needs.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlmodel import col, select

from langflow.api.utils import CurrentActiveUser, DbSession
from langflow.api.v1.triggers import _authorized_flow, _authorized_trigger
from langflow.services.authorization import FlowAction
from langflow.services.database.models.agent_profile.model import AgentProfile
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.trigger.model import Trigger, TriggerEvent
from langflow.services.database.models.trigger.schemas import (
    TriggerCreate,
    TriggerState,
    TriggerUpdate,
)
from langflow.services.deps import get_trigger_service
from langflow.services.triggers import ledger
from langflow.services.triggers.constants import TEST_DEDUPE_PREFIX
from langflow.services.triggers.schedule_config import (
    DEFAULT_TIMEZONE,
    MAX_SCHEDULE_INPUT_LENGTH,
    InvalidScheduleError,
    validate_schedule_config,
)
from langflow.services.triggers.scheduler import SCHEDULE_KIND

router = APIRouter(prefix="/schedules", tags=["Schedules"])

_MAX_RUNS = 50


def _as_utc(value: datetime | None) -> datetime | None:
    """SQLite hands back naive UTC; say so on the wire or browsers read it as local time."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


class ScheduleRunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    state: str
    attempt: int
    session_id: str | None = None
    job_id: UUID | None = None
    error: str | None = None
    manual: bool = False
    created_at: datetime | None = None
    updated_at: datetime | None = None

    _utc = field_validator("created_at", "updated_at")(_as_utc)


class ScheduleRead(BaseModel):
    id: UUID
    flow_id: UUID
    flow_name: str
    agent_name: str | None = None
    agent_picture: str | None = None
    name: str
    cron: str
    timezone: str
    input_value: str
    enabled: bool
    state: str
    next_fire_at: datetime | None = None
    last_fired_at: datetime | None = None
    last_error: str | None = None
    created_at: datetime | None = None
    last_run: ScheduleRunRead | None = None

    _utc = field_validator("next_fire_at", "last_fired_at", "created_at")(_as_utc)


class ScheduleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    flow_id: UUID
    cron: str = Field(min_length=1, max_length=120)
    timezone: str = Field(default=DEFAULT_TIMEZONE, max_length=64)
    input_value: str = Field(default="", max_length=MAX_SCHEDULE_INPUT_LENGTH)
    name: str | None = Field(default=None, max_length=255)
    enabled: bool = True


class ScheduleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cron: str | None = Field(default=None, min_length=1, max_length=120)
    timezone: str | None = Field(default=None, max_length=64)
    input_value: str | None = Field(default=None, max_length=MAX_SCHEDULE_INPUT_LENGTH)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    enabled: bool | None = None


def _run_read(event: TriggerEvent) -> ScheduleRunRead:
    run = ScheduleRunRead.model_validate(event)
    run.manual = (event.dedupe_key or "").startswith(f"{TEST_DEDUPE_PREFIX}:")
    return run


def _to_read(row: Trigger, flow: Flow, profile: AgentProfile | None, last: TriggerEvent | None) -> ScheduleRead:
    config = row.config or {}
    return ScheduleRead(
        id=row.id,
        flow_id=row.flow_id,
        flow_name=flow.name,
        agent_name=(profile.display_name if profile and profile.display_name else None),
        agent_picture=profile.avatar_picture if profile else None,
        name=row.name,
        cron=str(config.get("cron", "")),
        timezone=str(config.get("timezone", DEFAULT_TIMEZONE)),
        input_value=str(config.get("input_value", "")),
        enabled=row.state == TriggerState.ACTIVE.value,
        state=row.state,
        next_fire_at=row.next_fire_at,
        last_fired_at=row.last_fired_at,
        last_error=row.last_error,
        created_at=row.created_at,
        last_run=_run_read(last) if last else None,
    )


async def _latest_event(session, trigger_id: UUID) -> TriggerEvent | None:
    statement = (
        select(TriggerEvent)
        .where(TriggerEvent.trigger_id == trigger_id)
        .order_by(col(TriggerEvent.created_at).desc())
        .limit(1)
    )
    return (await session.exec(statement)).first()


async def _read(session, row: Trigger) -> ScheduleRead:
    flow = await session.get(Flow, row.flow_id)
    if flow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Schedule not found")
    profile = await session.get(AgentProfile, row.flow_id)
    return _to_read(row, flow, profile, await _latest_event(session, row.id))


async def _schedule_row(session, user: CurrentActiveUser, schedule_id: UUID, action: FlowAction) -> Trigger:
    row = await _authorized_trigger(
        service=get_trigger_service(), session=session, user=user, trigger_id=schedule_id, action=action
    )
    if row.kind != SCHEDULE_KIND:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Schedule not found")
    return row


def _validated(config: dict) -> dict:
    try:
        return validate_schedule_config(config)
    except InvalidScheduleError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc


async def _set_enabled(session, row: Trigger, *, enabled: bool) -> Trigger:
    service = get_trigger_service()
    try:
        if enabled and row.state != TriggerState.ACTIVE.value:
            return await service.enable(session, row=row)
        if not enabled and row.state == TriggerState.ACTIVE.value:
            return await service.disable(session, row=row)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return row


@router.get("", response_model=list[ScheduleRead])
@router.get("/", response_model=list[ScheduleRead], include_in_schema=False)
async def list_schedules(
    session: DbSession,
    current_user: CurrentActiveUser,
    flow_id: Annotated[UUID | None, Query(description="Only this flow's schedules")] = None,
) -> list[ScheduleRead]:
    """Every schedule on the caller's own flows, soonest next run first."""
    statement = (
        select(Trigger, Flow)
        .join(Flow, Flow.id == Trigger.flow_id)
        .where(Trigger.kind == SCHEDULE_KIND)
        .where(Flow.user_id == current_user.id)
    )
    if flow_id is not None:
        statement = statement.where(Trigger.flow_id == flow_id)
    rows = (await session.exec(statement)).all()
    if not rows:
        return []
    flow_ids = list({flow.id for _, flow in rows})
    profiles = {
        profile.flow_id: profile
        for profile in (await session.exec(select(AgentProfile).where(col(AgentProfile.flow_id).in_(flow_ids)))).all()
    }
    schedules = [_to_read(row, flow, profiles.get(flow.id), await _latest_event(session, row.id)) for row, flow in rows]
    # Enabled first, then by next fire time; paused ones keep creation order.
    schedules.sort(key=lambda s: (not s.enabled, s.next_fire_at is None, s.next_fire_at or s.created_at))
    return schedules


@router.post("", response_model=ScheduleRead, status_code=status.HTTP_201_CREATED)
@router.post("/", response_model=ScheduleRead, status_code=status.HTTP_201_CREATED, include_in_schema=False)
async def create_schedule(payload: ScheduleCreate, session: DbSession, current_user: CurrentActiveUser) -> ScheduleRead:
    """Schedule a flow the caller may write. Runs execute as the flow's owner."""
    flow = await _authorized_flow(session, current_user, payload.flow_id, FlowAction.WRITE)
    config = _validated(
        {
            "cron": payload.cron,
            "timezone": payload.timezone,
            "input_value": payload.input_value,
            # A person-facing schedule should not replay a backlog of missed
            # runs after downtime: one late "good morning" beats twelve.
            "catchup_policy": "skip",
        }
    )
    service = get_trigger_service()
    try:
        row = await service.create(
            session,
            payload=TriggerCreate(
                flow_id=payload.flow_id,
                name=payload.name or f"{flow.name} · {config['cron']}",
                kind=SCHEDULE_KIND,
                config=config,
                state=TriggerState.PENDING,
            ),
            owner_id=flow.user_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    if payload.enabled:
        row = await _set_enabled(session, row, enabled=True)
    return await _read(session, row)


@router.get("/{schedule_id}", response_model=ScheduleRead)
async def get_schedule(schedule_id: UUID, session: DbSession, current_user: CurrentActiveUser) -> ScheduleRead:
    row = await _schedule_row(session, current_user, schedule_id, FlowAction.READ)
    return await _read(session, row)


@router.patch("/{schedule_id}", response_model=ScheduleRead)
async def update_schedule(
    schedule_id: UUID, payload: ScheduleUpdate, session: DbSession, current_user: CurrentActiveUser
) -> ScheduleRead:
    row = await _schedule_row(session, current_user, schedule_id, FlowAction.WRITE)
    changes = payload.model_dump(exclude_unset=True, exclude_none=True)
    config_changes = {key: changes[key] for key in ("cron", "timezone", "input_value") if key in changes}
    if config_changes or "name" in changes:
        update = TriggerUpdate(
            **({"config": _validated({**(row.config or {}), **config_changes})} if config_changes else {}),
            **({"name": changes["name"]} if "name" in changes else {}),
        )
        try:
            row = await get_trigger_service().update(session, row=row, payload=update)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    if "enabled" in changes:
        row = await _set_enabled(session, row, enabled=changes["enabled"])
    return await _read(session, row)


@router.delete("/{schedule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_schedule(schedule_id: UUID, session: DbSession, current_user: CurrentActiveUser) -> Response:
    row = await _schedule_row(session, current_user, schedule_id, FlowAction.WRITE)
    await get_trigger_service().delete(session, row=row)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{schedule_id}/run", response_model=ScheduleRunRead, status_code=status.HTTP_202_ACCEPTED)
async def run_schedule_now(schedule_id: UUID, session: DbSession, current_user: CurrentActiveUser) -> ScheduleRunRead:
    """Queue one run right now through the normal ledger and dispatcher."""
    row = await _schedule_row(session, current_user, schedule_id, FlowAction.EXECUTE)
    if row.state == TriggerState.DEAD.value:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Schedule is dead and cannot run.")
    event, _created = await ledger.append_event(
        session,
        trigger_id=row.id,
        dedupe_key=f"{TEST_DEDUPE_PREFIX}:{uuid4()}",
        payload={"test": True, "manual": True},
    )
    return _run_read(event)


@router.get("/{schedule_id}/runs", response_model=list[ScheduleRunRead])
async def list_schedule_runs(
    schedule_id: UUID,
    session: DbSession,
    current_user: CurrentActiveUser,
    limit: Annotated[int, Query(ge=1, le=_MAX_RUNS)] = 20,
) -> list[ScheduleRunRead]:
    await _schedule_row(session, current_user, schedule_id, FlowAction.READ)
    statement = (
        select(TriggerEvent)
        .where(TriggerEvent.trigger_id == schedule_id)
        .order_by(col(TriggerEvent.created_at).desc())
        .limit(limit)
    )
    return [_run_read(event) for event in (await session.exec(statement)).all()]
