"""Routes that exist because two people can edit one flow.

Kept out of ``flows.py``: that module was already well past the file-size limit
before this feature, and these endpoints share no state with it.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import IntegrityError

from langflow.api.utils import CurrentActiveUser, DbSession
from langflow.api.utils.mcp.flow_secrets import persist_and_strip_mcp_secrets
from langflow.api.v1.authz_route_dependencies import AuthorizedReadFlow, AuthorizedWriteFlow
from langflow.api.v1.flow_conflict import (
    FlowVersionState,
    build_version_state,
    parse_if_match,
    require_repaired_flow_token,
)
from langflow.api.v1.flow_fork import FlowFork, build_fork_payload
from langflow.api.v1.flow_validation import flow_validation_error
from langflow.api.v1.flows import _flow_read_for_caller, _validate_catalog_policy_for_write
from langflow.api.v1.flows_helpers import _new_flow, _patch_flow
from langflow.services.database.models.flow.model import FlowRead, FlowUpdate, FlowWriteRead
from langflow.services.deps import get_catalog_policy_service, get_storage_service
from langflow.services.storage.service import StorageService

router = APIRouter(prefix="/flows", tags=["Flows"])


@router.get("/{flow_id}/version-state", response_model=FlowVersionState, status_code=200)
async def read_flow_version_state(
    *,
    session: DbSession,
    flow_id: UUID,  # noqa: ARG001
    flow: AuthorizedReadFlow,
):
    """Report which version of a flow is current, and who last changed it."""
    return await build_version_state(session, flow)


@router.post("/{flow_id}/fork", response_model=FlowRead, status_code=201)
async def fork_flow(
    *,
    session: DbSession,
    flow_id: UUID,  # noqa: ARG001
    flow: AuthorizedReadFlow,
    fork: FlowFork,
    current_user: CurrentActiveUser,
    storage_service: Annotated[StorageService, Depends(get_storage_service)],
):
    """Create an inert copy of a flow, optionally carrying a caller-supplied graph.

    Read access is deliberately enough: anyone who can open a flow can already
    export it and import the result, so requiring write here would block the
    conflict dialog's only exit without protecting anything. The copy is owned by
    whoever forked it and inherits no exposure from the source.
    """
    try:
        payload = build_fork_payload(_flow_read_for_caller(flow, current_user.id), fork)
    except ValidationError as exc:
        raise flow_validation_error(exc) from exc
    _validate_catalog_policy_for_write(payload.data, snapshot=get_catalog_policy_service().snapshot)
    await persist_and_strip_mcp_secrets(payload.data, current_user.id, session)

    # Two forks that start together both read "no such name yet" and both try to
    # write it. Retrying inside this request deadlocks on SQLite -- the loser waits
    # on a write lock the winner only releases at commit -- so the collision is
    # reported as the conflict it is, and the client is the one that tries again.
    try:
        return await _new_flow(
            session=session,
            flow=payload,
            user_id=current_user.id,
            storage_service=storage_service,
            propagate_unhandled_errors=True,
        )
    except IntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail="Another copy took that name first. Try duplicating again.",
        ) from exc


class FlowOverwrite(BaseModel):
    """The merged graph a person chose to write over the version they reviewed."""

    data: dict


@router.post("/{flow_id}/overwrite", response_model=FlowWriteRead, status_code=200)
async def overwrite_flow(
    *,
    session: DbSession,
    flow_id: UUID,  # noqa: ARG001
    flow: AuthorizedWriteFlow,
    overwrite: FlowOverwrite,
    current_user: CurrentActiveUser,
    storage_service: Annotated[StorageService, Depends(get_storage_service)],
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
):
    """Replace a flow with a merged graph; the replaced version stays in its history.

    This is the deliberate half of the conflict dialog, and it is still guarded.
    The caller sends the token it *reviewed*, not the stale one it was refused on
    and not nothing at all: writing unconditionally here would silently discard a
    fourth writer who landed while the dialog was open, reopening the lost update
    the whole feature exists to close. So the meaning is "replace the version I
    just looked at", and a flow that moved again is refused with a fresh 409.

    Nothing is archived as a copy. The replaced graph is the revision just before
    the overwrite's operations, recoverable from the flow's history while it is
    retained, and the operations that produced it keep their own authors.
    """
    expected = parse_if_match(if_match)
    if expected is None:
        raise HTTPException(
            status_code=428,
            detail=(
                "Overwriting requires an If-Match header naming the version you reviewed. "
                "Without it this write would silently discard anyone who saved in the meantime."
            ),
        )
    try:
        update = FlowUpdate(data=overwrite.data)
    except ValidationError as exc:
        raise flow_validation_error(exc) from exc
    _validate_catalog_policy_for_write(update.data, snapshot=get_catalog_policy_service().snapshot)

    await require_repaired_flow_token(session, flow, expected)
    await persist_and_strip_mcp_secrets(update.data, current_user.id, session, flow_id=flow.id)
    return await _patch_flow(
        session=session,
        db_flow=flow,
        flow=update,
        user_id=current_user.id,
        storage_service=storage_service,
        expected_version_token=expected,
    )
