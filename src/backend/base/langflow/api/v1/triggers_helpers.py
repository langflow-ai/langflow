"""List queries and response shaping for the triggers routes.

Kept beside ``triggers.py`` rather than in the service: visibility is an
authorization concern the route layer owns, and every guard stays next to the
route it serves.

Two lists:

* :func:`list_visible_triggers` - the caller's own view, across every flow they
  can read. Uses the plugin's SQL prefilter when available, otherwise checks
  read permission before paginating. Only a cross-user-fetch plugin may widen
  the fallback beyond owned flows.
* :func:`list_all_triggers` - the superuser operator view, across every user,
  with each owner's username.

Every ``TriggerRead`` leaves through :func:`present`, which fills the
server-computed ``allowed_actions`` / ``blocked_actions`` / ``reason`` from the
caller's effective flow permissions.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException
from lfx.integrations.errors import IntegrationPolicyBlockedError
from lfx.integrations.models import ConnectionRef
from sqlalchemy import case
from sqlalchemy.orm import defer
from sqlmodel import col, select

from langflow.services.authorization import (
    FlowAction,
    capability_probe,
    ensure_flow_permission,
    filter_visible_resources,
    restrict_to_owned_or_visible_scope,
    visible_scope_prefilter,
)
from langflow.services.authorization.fetch import cross_user_fetch_enabled
from langflow.services.authorization.utils import _resolve_authz_domain
from langflow.services.database.models.connection.model import Connection, ConnectionSecret
from langflow.services.database.models.connection.schemas import PersistedConnectionStatus
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.folder.model import Folder
from langflow.services.database.models.jobs.model import Job
from langflow.services.database.models.trigger.model import Trigger, TriggerCleanup, TriggerEvent
from langflow.services.database.models.trigger.schemas import (
    TriggerCaptureState,
    TriggerEventRead,
    TriggerRead,
    TriggerReason,
    TriggerState,
)
from langflow.services.database.models.user.model import User
from langflow.services.deps import get_settings_service
from langflow.services.triggers.capabilities import NO_ACCESS, TriggerCaller, trigger_capabilities
from langflow.services.triggers.capture import holds_for_sample, latest_captures, latest_samples, present_capture
from langflow.services.triggers.connection_recovery import as_utc, connection_failure
from langflow.services.triggers.error_codes import CodedTriggerError, last_error_code
from langflow.services.triggers.ownership import is_owned_by
from langflow.services.triggers.reconciliation import validate_single_trigger_per_flow

if TYPE_CHECKING:
    from datetime import datetime
    from uuid import UUID

    from sqlmodel.ext.asyncio.session import AsyncSession

    from langflow.services.database.models.user.model import UserRead

_MAX_JOB_ERROR_DEPTH = 8

#: States in which a trigger fed only by a listener process needs one running:
#: to receive events, or to fill a sample-only window that would arm it.
_LISTENER_FED_STATES = frozenset({TriggerState.ACTIVE.value, TriggerState.PENDING.value, TriggerState.PAUSED.value})


async def _may(user: User | UserRead, flow: Flow, action: FlowAction) -> bool:
    """Whether the route guard would allow ``action`` on ``flow``, without auditing the probe."""
    try:
        with capability_probe():
            await ensure_flow_permission(
                user,
                action,
                flow_id=flow.id,
                flow_user_id=flow.user_id,
                workspace_id=flow.workspace_id,
                folder_id=flow.folder_id,
            )
    except HTTPException:
        # An affordance answer fails closed: a refusal, a ceiling, or an
        # unavailable plugin all mean "do not offer it".
        return False
    return True


async def _reachable(user: User | UserRead, flow: Flow) -> bool:
    """Whether the per-trigger routes can load this flow for ``user`` at all.

    Asks the same question ``authorized_or_owner_scoped`` does: without a
    plugin that supports cross-user fetch, the routes are owner-scoped, so a superuser in the
    operator view cannot act on someone else's trigger through them.
    """
    if flow.user_id == user.id:
        return True
    if not await cross_user_fetch_enabled():
        return False
    return await _may(user, flow, FlowAction.READ)


async def _flow_caller(user: User | UserRead, flow: Flow) -> TriggerCaller:
    if not await _reachable(user, flow):
        return NO_ACCESS
    return TriggerCaller(
        can_write=await _may(user, flow, FlowAction.WRITE),
        can_execute=await _may(user, flow, FlowAction.EXECUTE),
        owns_connection=False,
    )


async def present(
    session: AsyncSession,
    rows: list[tuple[Trigger, Flow, str | None]],
    user: User | UserRead,
    *,
    with_flow_name: bool = True,
) -> list[TriggerRead]:
    """Shape ``(trigger, flow, owner_username)`` rows into responses for ``user``.

    Permissions are probed once per distinct flow, not once per trigger. A row
    the per-trigger routes could not load for ``user`` - the operator view's
    rows on other users' flows, or a plugin whose list prefilter is wider than
    its fetch - offers no per-trigger action.
    """
    connection_ids = {
        row.connection_id
        for row, _flow, _owner in rows
        if row.state == TriggerState.NEEDS_RECONNECT.value and row.connection_id is not None
    }
    connections = await _connection_metadata(session, connection_ids)
    # One query each for the page's newest captures and samples, never one per trigger.
    trigger_ids = [row.id for row, _flow, _owner in rows]
    captures = await latest_captures(session, trigger_ids)
    samples = await latest_samples(session, trigger_ids)
    sampling = {row.id for row, _flow, _owner in rows if holds_for_sample(row, captures.get(row.id))}
    resume_blocks = await _canvas_resume_blocks(session, rows, sampling=sampling)
    unheard = await _without_a_listener(session, rows)
    cleanup_errors: dict[UUID, str] = {}
    if rows:
        failures = (
            await session.exec(
                select(TriggerCleanup.trigger_id, TriggerCleanup.last_error)
                .where(
                    col(TriggerCleanup.trigger_id).in_([row.id for row, _flow, _owner in rows]),
                    col(TriggerCleanup.last_error).is_not(None),
                )
                .order_by(col(TriggerCleanup.available_at).desc())
            )
        ).all()
        for trigger_id, error in failures:
            cleanup_errors.setdefault(trigger_id, f"Remote webhook cleanup is pending. {error}.")
    callers: dict[UUID, TriggerCaller] = {}
    responses: list[TriggerRead] = []
    for row, flow, owner_username in rows:
        if flow.id not in callers:
            callers[flow.id] = await _flow_caller(user, flow)
        caller = callers[flow.id]
        # The trigger owner owns its connection, so only they may reconnect it.
        owns = caller is not NO_ACCESS and row.user_id == user.id
        connection, credential_updated_at = connections.get(row.connection_id, (None, None))
        recovery_reason = (
            await _connection_recovery_reason(session, row, connection, credential_updated_at)
            if row.state == TriggerState.NEEDS_RECONNECT.value
            else None
        )
        capture = captures.get(row.id)
        capture_read = present_capture(capture) if capture is not None else None
        caps = trigger_capabilities(
            row,
            caller=replace(caller, owns_connection=owns),
            recovery_reason=recovery_reason,
            resume_block=resume_blocks.get(flow.id),
            listener_unavailable=row.id in unheard,
            capture_open=capture_read is not None and capture_read.state is TriggerCaptureState.LISTENING,
            sample_armed=row.id in sampling,
        )
        responses.append(
            TriggerRead.model_validate(row).model_copy(
                update={
                    "reason": caps.reason,
                    "last_error_code": last_error_code(row.last_error),
                    "last_error": " ".join(filter(None, (row.last_error, cleanup_errors.get(row.id)))) or None,
                    "allowed_actions": list(caps.allowed_actions),
                    "blocked_actions": dict(caps.blocked_actions),
                    "flow_name": flow.name if with_flow_name else None,
                    "owner_username": owner_username,
                    "capture": capture_read,
                    "sample_event_id": samples.get(row.id),
                }
            )
        )
    return responses


def _whatsapp_job_error_detail(value: Any) -> str | None:
    """Project fixed provider guidance without returning a job's private error text."""
    try:
        from lfx_whatsapp._client import PUBLIC_ERROR_MESSAGES
    except ImportError:
        return None

    pending = [value]
    for _ in range(64):
        if not pending:
            break
        item = pending.pop()
        if isinstance(item, str):
            for message in PUBLIC_ERROR_MESSAGES:
                if message in item[:8192]:
                    return message
        elif isinstance(item, dict):
            pending.extend(list(item.values())[:16])
        elif isinstance(item, list):
            pending.extend(item[:16])
    return None


def _job_error_message(value: Any, *, depth: int = 0) -> str | None:
    """Read the primary error field without copying traceback or diagnostic metadata."""
    if depth >= _MAX_JOB_ERROR_DEPTH:
        return None
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, dict):
        for key in ("message", "error", "detail", "text"):
            if message := _job_error_message(value.get(key), depth=depth + 1):
                return message
    return None


async def present_events(
    session: AsyncSession, trigger: Trigger, rows: list[TriggerEvent], user: User | UserRead
) -> list[TriggerEventRead]:
    """Add safe failure guidance after the route has authorized this trigger's flow."""
    jobs = {}
    # Discord flow owners retain the same primary diagnostics as their workflow
    # run API. Sharing flow read access does not share those private run errors.
    owner_diagnostics = trigger.kind in {"discord.message", "discord.mention"} and trigger.user_id == user.id
    job_ids = {
        row.job_id for row in rows if row.state == "failed" and row.error == "job_failed" and row.job_id is not None
    }
    if (trigger.kind == "whatsapp.event" or owner_diagnostics) and job_ids:
        statement = select(Job.job_id, Job.error).where(
            col(Job.job_id).in_(job_ids), Job.flow_id == trigger.flow_id, Job.user_id == trigger.user_id
        )
        if owner_diagnostics:
            # A transfer can leave historical jobs and triggers under the old
            # execution owner. Read sharing must not restore owner diagnostics.
            statement = statement.join(Flow, Flow.id == Job.flow_id).where(Flow.user_id == user.id)
        jobs = dict((await session.exec(statement)).all())
    return [
        TriggerEventRead.model_validate(row).model_copy(
            update={
                "error_detail": (
                    _job_error_message(jobs[row.job_id])
                    if owner_diagnostics
                    else _whatsapp_job_error_detail(jobs[row.job_id])
                )
                if row.job_id in jobs
                else None
            }
        )
        for row in rows
    ]


async def _without_a_listener(session: AsyncSession, rows: list[tuple[Trigger, Flow, str | None]]) -> set[UUID]:
    """Triggers only a listener process can feed, when none is running.

    An active one is armed and would otherwise read as healthy while it never
    receives an event. A pending or paused one could not fill a sample-only
    window. The database is asked at most once per call, and only when the page
    holds a trigger the answer could change.
    """
    from langflow.services.triggers.listeners.availability import listener_running, needs_listener

    waiting = {row.id for row, _flow, _owner in rows if row.state in _LISTENER_FED_STATES and needs_listener(row)}
    if not waiting or await listener_running(session):
        return set()
    return waiting


async def _canvas_resume_blocks(
    session: AsyncSession, rows: list[tuple[Trigger, Flow, str | None]], *, sampling: set[UUID] | None = None
) -> dict[UUID, TriggerReason]:
    """Check the displayed resume candidates in one query without loading every flow.

    ``sampling`` holds the active rows that are on only for a sample, which
    still offer a resume.
    """
    flow_ids = {
        flow.id
        for row, flow, _ in rows
        if row.state not in {TriggerState.ACTIVE.value, TriggerState.DEAD.value} or row.id in (sampling or set())
    }
    if not flow_ids:
        return {}
    blocks: dict[UUID, TriggerReason] = {}
    canvases = await session.exec(select(Flow.id, col(Flow.data)["nodes"]).where(col(Flow.id).in_(flow_ids)))
    for flow_id, nodes in canvases:
        try:
            validate_single_trigger_per_flow({"nodes": nodes})
        except CodedTriggerError:
            blocks[flow_id] = TriggerReason.MULTIPLE_TRIGGERS
    return blocks


async def _connection_metadata(
    session: AsyncSession, connection_ids: set[UUID]
) -> dict[UUID, tuple[Connection, datetime | None]]:
    """Each connection with the time its credential was last stored, in one query.

    Only non-secret metadata is loaded. Keeping the rows in the session also
    lets readiness validators use its identity map.
    """
    if not connection_ids:
        return {}
    statement = (
        select(Connection, ConnectionSecret.updated_at)
        .outerjoin(ConnectionSecret, col(ConnectionSecret.connection_id) == col(Connection.id))
        .where(col(Connection.id).in_(connection_ids))
    )
    return {
        connection.id: (connection, credential_updated_at)
        for connection, credential_updated_at in (await session.exec(statement)).all()
    }


async def recovery_reason_for(session: AsyncSession, row: Trigger) -> TriggerReason | None:
    """The connection recovery reason ``present`` gives ``row``, or ``None`` when it needs no reconnect.

    A route that refuses ``row`` passes it to ``trigger_reason`` so the refusal
    uses the reason the trigger's badge shows. For example, a trigger whose
    connection was repaired reads ``ready_to_resume``, not ``needs_reconnect``.
    """
    if row.state != TriggerState.NEEDS_RECONNECT.value:
        return None
    connections = await _connection_metadata(session, {row.connection_id} if row.connection_id is not None else set())
    connection, credential_updated_at = connections.get(row.connection_id, (None, None))
    return await _connection_recovery_reason(session, row, connection, credential_updated_at)


async def _connection_recovery_reason(
    session: AsyncSession, row: Trigger, connection: Connection | None, credential_updated_at: datetime | None
) -> TriggerReason:
    """Read current connection metadata without arming or contacting the provider."""
    if connection is None or row.user_id is None or not is_owned_by(connection, row.user_id):
        return TriggerReason.NEEDS_RECONNECT
    try:
        ref = ConnectionRef.parse((row.config or {}).get("connection", ""))
    except ValueError:
        return TriggerReason.CONFIG_INVALID
    if (
        connection.provider_key != row.kind.split(".", 1)[0]
        or (row.provider is not None and connection.provider_key != row.provider)
        or (ref.provider, ref.name) != (connection.provider_key, connection.name)
    ):
        return TriggerReason.CONFIG_INVALID
    if connection.status != PersistedConnectionStatus.READY.value:
        return TriggerReason.NEEDS_RECONNECT
    if not connection.allow_non_interactive:
        return TriggerReason.CONSENT_REQUIRED
    failed_at, consent_required = connection_failure(row)
    replaced_at = as_utc(credential_updated_at)
    if replaced_at is None or (not consent_required and (failed_at is None or replaced_at <= failed_at)):
        return TriggerReason.NEEDS_RECONNECT

    from langflow.services.triggers.constants import SLACK_TRIGGER_KINDS
    from langflow.services.triggers.providers.registry import source_kinds

    mechanism = (row.config or {}).get("mechanism_id")
    if not isinstance(mechanism, str):
        return TriggerReason.CONFIG_INVALID
    try:
        if row.kind in SLACK_TRIGGER_KINDS:
            from langflow.services.triggers.providers.slack.arming import SlackArming, check_ready_to_arm

            await check_ready_to_arm(
                session,
                kind=row.kind,
                config=row.config or {},
                arming=SlackArming(connection_id=connection.id, mechanism_id=mechanism),
            )
        elif row.kind in source_kinds():
            from langflow.services.triggers.source_arming import SourceArming, check_ready

            await check_ready(
                session,
                kind=row.kind,
                config=row.config,
                arming=SourceArming(connection_id=connection.id, mechanism_id=mechanism),
            )
        else:
            return TriggerReason.CONFIG_INVALID
    except ValueError:
        return TriggerReason.NEEDS_RECONNECT
    except IntegrationPolicyBlockedError:
        return TriggerReason.CONFIG_INVALID
    return TriggerReason.READY_TO_RESUME


async def present_one(session: AsyncSession, user: User | UserRead, row: Trigger) -> TriggerRead:
    """One trigger the caller already reached through ``_authorized_trigger``.

    The flow is in the session's identity map from that authorization, so this
    does not query again.
    """
    flow = await session.get(Flow, row.flow_id)
    if flow is None:  # pragma: no cover - the FK cascade deletes the trigger with its flow
        return TriggerRead.model_validate(row).model_copy(update={"last_error_code": last_error_code(row.last_error)})
    (response,) = await present(session, [(row, flow, None)], user, with_flow_name=False)
    return response


def _filtered(statement, *, provider: str | None, state: TriggerState | None, flow_id: UUID | None = None):
    if provider is not None:
        statement = statement.where(Trigger.provider == provider)
    if state is not None:
        statement = statement.where(Trigger.state == state.value)
    if flow_id is not None:
        statement = statement.where(Trigger.flow_id == flow_id)
    return statement


def _newest_first(statement, *, limit: int, offset: int):
    return statement.order_by(col(Trigger.created_at).desc(), col(Trigger.id).desc()).offset(offset).limit(limit)


async def list_visible_triggers(
    session: AsyncSession,
    user: User | UserRead,
    *,
    provider: str | None,
    state: TriggerState | None,
    limit: int,
    offset: int,
) -> list[tuple[Trigger, Flow, str | None]]:
    """Triggers on every flow ``user`` can read, newest first."""
    owned = col(Flow.user_id) == user.id
    # The flow's JSON is never read here; a page of 200 rows must not load it.
    statement = select(Trigger, Flow).join(Flow, col(Flow.id) == col(Trigger.flow_id)).options(defer(Flow.data))
    visibility = await visible_scope_prefilter(user, resource_type="flow", act=FlowAction.READ)
    if visibility is not None:
        workspace = case((col(Flow.folder_id).is_not(None), Folder.workspace_id), else_=Flow.workspace_id)
        statement = restrict_to_owned_or_visible_scope(
            statement.outerjoin(Folder, col(Folder.id) == col(Flow.folder_id)),
            id_column=Flow.id,
            owner_clause=owned,
            workspace_expression=workspace,
            project_column=Flow.folder_id,
            visibility=visibility,
        )
    elif not await cross_user_fetch_enabled():
        statement = statement.where(owned)
    statement = _filtered(statement, provider=provider, state=state)
    if visibility is not None or not get_settings_service().auth_settings.AUTHZ_ENABLED:
        statement = _newest_first(statement, limit=limit, offset=offset)
        return [(trigger, flow, None) for trigger, flow in (await session.exec(statement)).all()]
    return await _readable_trigger_page(session, user, statement, limit=limit, offset=offset)


async def _readable_trigger_page(
    session: AsyncSession, user: User | UserRead, statement, *, limit: int, offset: int
) -> list[tuple[Trigger, Flow, str | None]]:
    """Apply read permission before the page window without loading the whole table."""
    batch_size = 200
    scanned = 0
    result: list[tuple[Trigger, Flow, str | None]] = []
    while True:
        batch = _newest_first(statement, limit=batch_size, offset=scanned)
        rows = (await session.exec(batch)).all()
        if not rows:
            return result
        flows = list({flow.id: flow for _trigger, flow in rows}.values())
        visible = await filter_visible_resources(
            user,
            resource_type="flow",
            candidates=flows,
            domain_extractor=lambda flow: _resolve_authz_domain(flow.workspace_id, flow.folder_id),
            owner_extractor=lambda flow: flow.user_id,
            act=FlowAction.READ,
        )
        visible_ids = {flow.id for flow in visible}
        for trigger, flow in rows:
            if flow.id not in visible_ids:
                continue
            if offset:
                offset -= 1
                continue
            result.append((trigger, flow, None))
            if len(result) == limit:
                return result
        scanned += len(rows)
        if len(rows) < batch_size:
            return result


async def list_all_triggers(
    session: AsyncSession,
    *,
    flow_id: UUID | None,
    provider: str | None,
    state: TriggerState | None,
    limit: int,
    offset: int,
) -> list[tuple[Trigger, Flow, str | None]]:
    """Every user's triggers, newest first, with each owner's username. Superuser only."""
    statement = (
        select(Trigger, Flow, User.username)
        .join(Flow, col(Flow.id) == col(Trigger.flow_id))
        .join(User, col(User.id) == col(Trigger.user_id))
        .options(defer(Flow.data))
    )
    statement = _newest_first(
        _filtered(statement, provider=provider, state=state, flow_id=flow_id), limit=limit, offset=offset
    )
    return [(trigger, flow, username) for trigger, flow, username in (await session.exec(statement)).all()]
