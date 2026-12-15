"""Read recorded runs of a flow and one component's inputs and outputs in a run.

The canvas run inspector uses these routes. Records come from the native tracer's spans, so
nothing is returned when tracing is off (``native_tracing_enabled`` in ``/config``).

Both routes need read access to the flow, the same as ``/monitor/builds`` and
``/monitor/transactions``. A flow the caller cannot read answers 404, never 403, so a flow ID is
not an existence oracle. A run ID is only read through the flow it belongs to.

Query and redaction logic lives in ``langflow.services.tracing.inspection``.
"""

from datetime import datetime
from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy.orm import InstrumentedAttribute

from langflow.api.utils import DbSession
from langflow.api.utils.execution_errors import SAFE_WORKFLOW_ERROR_MESSAGE
from langflow.services.auth.utils import get_current_active_user
from langflow.services.authorization import FlowAction, ensure_flow_permission
from langflow.services.authorization.fetch import authorized_or_owner_scoped, deny_to_404
from langflow.services.database.models.flow.model import Flow, is_virtual_flow_id
from langflow.services.database.models.user.model import User
from langflow.services.deps import get_settings_service
from langflow.services.tracing.inspection import (
    ComponentRunRecord,
    RunListResponse,
    RunNotInFlowError,
    get_component_run_record,
    list_flow_runs,
)

router = APIRouter(prefix="/monitor/runs", tags=["Monitor"])

_FLOW_NOT_FOUND = "Flow not found"
_RUN_NOT_FOUND = "Run not found"
_RUNS_DEFAULT_LIMIT = 20
_RUNS_MAX_LIMIT = 100
# Vertex IDs are short (``ChatInput-ab12c``); the cap only bounds the span IDs derived from one.
_COMPONENT_ID_MAX_LENGTH = 255


async def _readable_flow_or_404(session: DbSession, *, flow_id: UUID, user: User) -> Flow:
    """Load a flow the caller may read (share-aware), or answer 404.

    The OSS pass-through keeps the lookup owner-scoped. A registered authorization plugin that
    supports cross-user fetch loads by ID and decides with ``ensure_flow_permission``; its deny
    becomes a 404 as well.
    """
    if is_virtual_flow_id(flow_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_FLOW_NOT_FOUND)
    flow = await authorized_or_owner_scoped(
        session,
        Flow,
        # SQLModel types columns as their values; the helper takes the mapped attributes.
        id_column=cast("InstrumentedAttribute", Flow.id),
        resource_id=flow_id,
        owner_column=cast("InstrumentedAttribute", Flow.user_id),
        owner_id=user.id,
    )
    if flow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_FLOW_NOT_FOUND)
    try:
        await ensure_flow_permission(
            user,
            FlowAction.READ,
            flow_id=flow.id,
            flow_user_id=flow.user_id,
            workspace_id=getattr(flow, "workspace_id", None),
            folder_id=getattr(flow, "folder_id", None),
        )
    except HTTPException as exc:
        raise deny_to_404(exc, detail=_FLOW_NOT_FOUND) from exc
    return flow


@router.get("", dependencies=[Depends(get_current_active_user)])
async def list_flow_runs_route(
    flow_id: Annotated[UUID, Query()],
    session: DbSession,
    current_user: Annotated[User, Depends(get_current_active_user)],
    limit: Annotated[int, Query(ge=1, le=_RUNS_MAX_LIMIT)] = _RUNS_DEFAULT_LIMIT,
    before: Annotated[datetime | None, Query(description="Return runs that started before this time.")] = None,
    before_run_id: Annotated[
        UUID | None,
        Query(description="With before, also return runs that started at that time and sort after this run."),
    ] = None,
) -> RunListResponse:
    """List recorded runs of a flow, newest first, without their payloads.

    Pass the response's ``next_before`` and ``next_before_run_id`` as ``before`` and
    ``before_run_id`` to read the next page.
    """
    if before_run_id is not None and before is None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="before_run_id requires before")
    flow = await _readable_flow_or_404(session, flow_id=flow_id, user=current_user)
    return await list_flow_runs(session, flow=flow, limit=limit, before=before, before_run_id=before_run_id)


@router.get("/{run_id}/components/{component_id}", dependencies=[Depends(get_current_active_user)])
async def get_component_run_record_route(
    run_id: UUID,
    component_id: Annotated[str, Path(min_length=1, max_length=_COMPONENT_ID_MAX_LENGTH)],
    flow_id: Annotated[UUID, Query()],
    session: DbSession,
    current_user: Annotated[User, Depends(get_current_active_user)],
    execution: Annotated[
        int | None, Query(ge=1, description="Return only this build of the component, counting from 1.")
    ] = None,
) -> ComponentRunRecord:
    """Return what one component received and returned in one run, with redaction annotations.

    ``state`` is ``run_not_found`` until the run's trace is written, which happens when the run
    ends. A run of a different flow answers 404. Only the flow's owner gets a component's error
    text; other readers get the generic message that build streams send them.

    A component in a loop has one execution per build. Pass ``execution`` to load one build;
    ``execution_count`` reports how many there are.
    """
    flow = await _readable_flow_or_404(session, flow_id=flow_id, user=current_user)
    settings = get_settings_service().settings
    try:
        return await get_component_run_record(
            session,
            flow=flow,
            run_id=run_id,
            component_id=component_id,
            max_text_length=settings.max_text_length,
            max_items_length=settings.max_items_length,
            withheld_error_message=None if flow.user_id == current_user.id else SAFE_WORKFLOW_ERROR_MESSAGE,
            execution=execution,
        )
    except RunNotInFlowError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_RUN_NOT_FOUND) from exc
