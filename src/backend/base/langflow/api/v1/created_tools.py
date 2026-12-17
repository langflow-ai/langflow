"""CRUD for a project's created tools: ``/api/v1/projects/{project_id}/tools``.

A created tool is stored as a Flow row (see ``langflow.helpers.created_tools``). Every route checks the
project the way ``read_project`` does; an unknown or foreign project, or a tool outside it, is a 404.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Path, Response, status
from sqlalchemy.exc import IntegrityError
from sqlmodel import col, select

from langflow.api.utils import CurrentActiveUser, DbSession
from langflow.api.utils.flow_utils import begin_flow_deletion_transaction, cascade_delete_flow
from langflow.api.v1.schemas.created_tools import CreatedTool, CreatedToolCreate, CreatedToolSummary, CreatedToolUpdate
from langflow.helpers.created_tools import (
    api_fields,
    apply_definition,
    is_created_tool,
    not_created_tool_clause,
    stored_node,
    summary,
    unique_row_name,
)
from langflow.services.authorization import ProjectAction, ensure_project_permission
from langflow.services.authorization.fetch import deny_to_404
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.folder.model import Folder
from langflow.services.deps import get_authorization_service

router = APIRouter(prefix="/projects/{project_id}/tools", tags=["Created Tools"])

ProjectId = Annotated[UUID, Path()]
_PROJECT_NOT_FOUND = "Project not found"
_TOOL_NOT_FOUND = "Tool not found"


async def _project(session: DbSession, project_id: UUID, user: CurrentActiveUser, act: ProjectAction) -> Folder:
    authz = get_authorization_service()
    # Same fetch as read_project: cross-user only when a plugin decides access.
    share_aware = await authz.supports_cross_user_fetch() and await authz.is_enabled()
    stmt = select(Folder).where(Folder.id == project_id)
    if not share_aware:
        stmt = stmt.where(Folder.user_id == user.id)
    project = (await session.exec(stmt)).first()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_PROJECT_NOT_FOUND)
    try:
        await ensure_project_permission(
            user, act, project_id=project.id, project_user_id=project.user_id, workspace_id=project.workspace_id
        )
    except HTTPException as exc:
        raise deny_to_404(exc, detail=_PROJECT_NOT_FOUND) from exc
    return project


async def _tool(session: DbSession, project: Folder, tool_id: UUID) -> Flow:
    tool = await session.get(Flow, tool_id)
    if tool is None or not is_created_tool(tool) or tool.folder_id != project.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_TOOL_NOT_FOUND)
    return tool


def _name_taken(name: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f'A tool named "{name}" already exists.')


async def _refuse_taken_name(session: DbSession, project: Folder, name: str, tool_id: UUID | None = None) -> None:
    stmt = select(Flow).where(Flow.folder_id == project.id, Flow.action_name == name, ~not_created_tool_clause())
    for existing in (await session.exec(stmt)).all():
        if existing.id != tool_id and is_created_tool(existing):
            raise _name_taken(name)


async def _commit(session: DbSession, tool: Flow) -> CreatedTool:
    """Commit, reporting a concurrent save of the same name as the 409 the pre-check gives."""
    name = str(tool.action_name)  # a rollback expires the row, so read it first
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        # Flow names are unique per user (unique_flow_name); a request racing ours took this one.
        if "name" not in str(exc.orig).lower():
            raise
        raise _name_taken(name) from exc
    await session.refresh(tool)
    return _created_tool(tool)


def _created_tool(tool: Flow) -> CreatedTool:
    return CreatedTool.model_validate({**summary(tool), "node": stored_node(tool)})


@router.get("", response_model=list[CreatedToolSummary])
async def list_created_tools(project_id: ProjectId, session: DbSession, current_user: CurrentActiveUser):
    project = await _project(session, project_id, current_user, ProjectAction.READ)
    stmt = select(Flow).where(Flow.folder_id == project.id, col(Flow.is_component).is_(True))
    tools = (await session.exec(stmt.where(~not_created_tool_clause()))).all()
    return [CreatedToolSummary.model_validate(summary(tool)) for tool in tools if is_created_tool(tool)]


@router.get("/{tool_id}", response_model=CreatedTool)
async def read_created_tool(project_id: ProjectId, tool_id: UUID, session: DbSession, current_user: CurrentActiveUser):
    project = await _project(session, project_id, current_user, ProjectAction.READ)
    return _created_tool(await _tool(session, project, tool_id))


@router.post("", response_model=CreatedTool, status_code=status.HTTP_201_CREATED)
async def create_created_tool(
    project_id: ProjectId, body: CreatedToolCreate, session: DbSession, current_user: CurrentActiveUser
):
    project = await _project(session, project_id, current_user, ProjectAction.WRITE)
    await _refuse_taken_name(session, project, body.name)
    tool = Flow(
        name=await unique_row_name(session, body.name, current_user.id),
        user_id=current_user.id,
        folder_id=project.id,
        workspace_id=project.workspace_id,
    )
    await apply_definition(
        session,
        tool,
        user_id=current_user.id,
        name=body.name,
        description=body.description,
        node=body.node,
        fields=body.fields,
    )
    session.add(tool)
    return await _commit(session, tool)


@router.patch("/{tool_id}", response_model=CreatedTool)
async def update_created_tool(
    project_id: ProjectId, tool_id: UUID, body: CreatedToolUpdate, session: DbSession, current_user: CurrentActiveUser
):
    project = await _project(session, project_id, current_user, ProjectAction.WRITE)
    tool = await _tool(session, project, tool_id)
    name = body.name or tool.action_name or ""
    if name != tool.action_name:
        await _refuse_taken_name(session, project, name, tool.id)
        tool.name = await unique_row_name(session, name, tool.user_id)
    await apply_definition(
        session,
        tool,
        user_id=current_user.id,
        name=name,
        description=body.description or tool.action_description or "",
        node=body.node if body.node is not None else stored_node(tool),
        fields=body.fields if body.fields is not None else api_fields(tool),
    )
    tool.updated_at = datetime.now(timezone.utc)
    session.add(tool)
    return await _commit(session, tool)


@router.delete("/{tool_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_created_tool(
    project_id: ProjectId, tool_id: UUID, session: DbSession, current_user: CurrentActiveUser
):
    project = await _project(session, project_id, current_user, ProjectAction.WRITE)
    tool = await _tool(session, project, tool_id)
    await begin_flow_deletion_transaction(session)
    await cascade_delete_flow(session, tool.id)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
