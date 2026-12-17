"""Created tools: a project's named, reusable tools, each stored as a Flow row.

A created tool is a ``Flow`` with ``is_component=True`` in the project's folder, tagged ``created_tool``.
``action_name`` is the name the model sees, ``action_description`` its description, and ``data`` holds the
one component node plus ``created_tool: {version, component_type, fields}``. ``fields`` maps an input to
``"fixed"`` or ``"model"``. A fixed field's value lives only in the node template, so the existing secret
scrubbers see every stored value.
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import TYPE_CHECKING, Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import String, cast, not_, or_
from sqlmodel import col, select

from langflow.helpers.flow import generate_unique_flow_name
from langflow.services.authorization import FlowAction, ensure_flow_permission
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.user.model import User

if TYPE_CHECKING:
    from lfx.services.authorization.base import ExecutionPrincipal
    from sqlmodel.ext.asyncio.session import AsyncSession

    from langflow.api.v1.schemas.created_tools import FieldSpec

CREATED_TOOL_TAG = "created_tool"
CREATED_TOOL_VERSION = 1


def is_created_tool(flow: Flow | None) -> bool:
    return flow is not None and bool(flow.is_component) and CREATED_TOOL_TAG in (flow.tags or [])


def refuse_generic_write(
    existing: Flow | None = None, tags: list[str] | None = None, project_id: UUID | None = None
) -> None:
    """Refuse a generic flow write that would create or change a created tool.

    A row that is a created tool before the write, or carries the tag after it, changes only through
    ``/api/v1/projects/{project_id}/tools``, which validates the name and fields.
    """
    if (existing is not None and is_created_tool(existing)) or CREATED_TOOL_TAG in (tags or []):
        project = existing.folder_id if existing is not None else project_id
        where = f"/api/v1/projects/{project}/tools" if project else "their project's tools API"
        detail = f"Created tools can only be changed through {where}."
        raise HTTPException(status_code=400, detail=detail)


def not_created_tool_clause():
    """SQL filter keeping created tools out of the saved-component listing and the flow pickers."""
    return or_(col(Flow.tags).is_(None), not_(cast(col(Flow.tags), String).like(f'%"{CREATED_TOOL_TAG}"%')))


def stored_node(flow: Flow) -> dict:
    return deepcopy(((flow.data or {}).get("nodes") or [{}])[0])


def _template(node: dict) -> dict:
    return ((node.get("data") or {}).get("node") or {}).get("template") or {}


def _modes(flow: Flow) -> dict[str, str]:
    return dict(((flow.data or {}).get("created_tool") or {}).get("fields") or {})


def _api_fields(modes: dict[str, str], node: dict) -> dict[str, Any]:
    template = _template(node)
    return {
        name: "model" if mode == "model" else {"fixed": (template.get(name) or {}).get("value")}
        for name, mode in modes.items()
    }


def api_fields(flow: Flow, node: dict | None = None) -> dict[str, Any]:
    """Return ``{field: {"fixed": value} | "model"}``, taking fixed values from ``node`` (default: the stored one)."""
    return _api_fields(_modes(flow), node if node is not None else stored_node(flow))


def tool_copy(tool_id: Any, name: str | None, description: str | None, data: dict) -> dict[str, Any]:
    """The portable form of a created tool (export file, deployment snapshot), from its already-scrubbed data."""
    node = deepcopy((data.get("nodes") or [{}])[0])
    modes = dict((data.get("created_tool") or {}).get("fields") or {})
    return {
        "id": str(tool_id),
        "name": name,
        "description": description,
        "node": node,
        "fields": _api_fields(modes, node),
    }


def created_tool_digest(flow: Flow) -> str:
    """Fingerprint what an in-flight call depends on: the model-facing name and every field's mode and value."""
    modes = _modes(flow)
    template = _template(stored_node(flow))
    values = {k: v for k, v in template.items() if k != "code" and modes.get(k) != "model"}
    payload = json.dumps({"name": flow.action_name, "fields": modes, "values": values}, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


def summary(flow: Flow) -> dict[str, Any]:
    node = stored_node(flow)
    return {
        "id": flow.id,
        "project_id": flow.folder_id,
        "name": flow.action_name or "",
        "description": flow.action_description or "",
        "component_type": ((flow.data or {}).get("created_tool") or {}).get("component_type") or "",
        "icon": flow.icon or ((node.get("data") or {}).get("node") or {}).get("icon"),
        "fields": api_fields(flow, node),
        "updated_at": flow.updated_at,
    }


async def apply_definition(
    session: AsyncSession,
    flow: Flow,
    *,
    user_id: UUID,
    name: str,
    description: str,
    node: dict,
    fields: dict[str, FieldSpec] | dict[str, Any],
) -> None:
    """Write a definition onto ``flow``: fixed values go into the node template, modes into ``created_tool``.

    MCP credentials then move to the user's encrypted server rows and global variables, as on a flow write.
    """
    from langflow.api.utils.mcp.flow_secrets import persist_and_strip_mcp_secrets

    node = deepcopy(node)
    template = _template(node)
    inputs = {k for k, v in template.items() if isinstance(v, dict) and k != "code"}
    # FastAPI's validation-error shape, so a client can show each error on its field.
    errors = [
        {
            "type": "value_error",
            "loc": ["body", "fields", field_name],
            "msg": "code can't be a field." if field_name == "code" else "This component has no such field.",
        }
        for field_name in sorted(set(fields) - inputs)
    ]
    if errors:
        raise HTTPException(status_code=422, detail=errors)
    modes: dict[str, str] = {}
    for field_name, spec in fields.items():
        if spec == "model":
            modes[field_name] = "model"
        else:
            modes[field_name] = "fixed"
            template[field_name]["value"] = spec.get("fixed") if isinstance(spec, dict) else spec.fixed
    from langflow.api.v1.flows import validate_catalog_policy_for_write
    from langflow.services.deps import get_catalog_policy_service

    validate_catalog_policy_for_write({"nodes": [node]}, snapshot=get_catalog_policy_service().snapshot)
    flow.action_name = name
    flow.action_description = description
    flow.is_component = True
    flow.tags = [CREATED_TOOL_TAG]
    flow.data = {
        "nodes": [node],
        "edges": [],
        "created_tool": {"version": CREATED_TOOL_VERSION, "component_type": node["data"]["type"], "fields": modes},
    }
    await persist_and_strip_mcp_secrets(flow.data, user_id, session, flow_id=flow.id)


async def unique_row_name(session: AsyncSession, name: str, user_id: UUID | None) -> str:
    # Flow names are unique per user, while action names are unique only per project.
    return await generate_unique_flow_name(name, user_id, session)


async def _project_tool(session: AsyncSession, tool_id: Any, folder_id: UUID | None) -> Flow | None:
    try:
        tool = await session.get(Flow, UUID(str(tool_id)))
    except ValueError:
        return None
    return (
        tool
        if tool is not None and is_created_tool(tool) and folder_id is not None and tool.folder_id == folder_id
        else None
    )


async def load_created_tool_for_run(
    session: AsyncSession,
    *,
    flow_id: str,
    tool_id: str,
    user_id: Any,
    principal: ExecutionPrincipal | None,
) -> dict[str, Any] | None:
    """Return the definition a run builds, or None when the tool isn't available to this run's flow and user.

    The tool must sit in the running flow's project and the run's user must be allowed to read it. Its node
    then goes through the same code-execution checks a canvas node gets, which raise their own refusal.
    """
    from lfx.utils.flow_validation import prepare_flow_build_for_user

    # Public runs never use the owner's settings, and a created tool's fixed values are the owner's settings.
    if principal is not None and principal.kind == "anonymous_public":
        return None
    try:
        flow = await session.get(Flow, UUID(str(flow_id)))
        user = await session.get(User, UUID(str(user_id)))
    except ValueError:
        return None
    tool = await _project_tool(session, tool_id, flow.folder_id if flow is not None else None)
    if tool is None or user is None or not user.is_active:
        return None
    try:
        await ensure_flow_permission(
            user,
            FlowAction.READ,
            flow_id=tool.id,
            flow_user_id=tool.user_id,
            workspace_id=tool.workspace_id,
            folder_id=tool.folder_id,
        )
    except HTTPException:
        return None
    node = stored_node(tool)
    sanitized = await prepare_flow_build_for_user({"nodes": [node], "edges": []}, is_superuser=user.is_superuser)
    if sanitized is not None:
        node = sanitized["nodes"][0]
    return {
        "name": tool.action_name,
        "description": tool.action_description,
        "code": _template(node).get("code", {}).get("value"),
        "template": _template(node),
        "fields": _modes(tool),
        "digest": created_tool_digest(tool),
    }


async def current_created_tool_digest(session: AsyncSession, *, flow: Flow, tool_id: Any) -> str | None:
    """Digest of the tool as saved now, or None when it was deleted or the flow left its project."""
    tool = await _project_tool(session, tool_id, flow.folder_id)
    return created_tool_digest(tool) if tool is not None else None


def created_rows(data: dict | None) -> list[dict]:
    """Every ``kind: "created"`` row on the flow's Agent nodes."""
    rows: list[dict] = []
    for node in (data or {}).get("nodes") or []:
        field = _template(node if isinstance(node, dict) else {}).get("tool_catalog")
        value = field.get("value") if isinstance(field, dict) else None
        rows.extend(r for r in value or [] if isinstance(r, dict) and r.get("kind") == "created")
    return rows


async def embed_created_tools(
    session: AsyncSession, flow: Any, flow_dict: dict, *, known_variable_names: frozenset[str]
) -> None:
    """Add a scrubbed copy of each created tool ``flow`` uses as ``flow_dict["created_tools"]``."""
    from langflow.api.utils import strip_flow_secrets

    copies = []
    for tool_id in dict.fromkeys(str(r.get("tool_id")) for r in created_rows(flow.data)):
        tool = await _project_tool(session, tool_id, flow.folder_id)
        if tool is None:
            continue
        # Only the tool's owner may export its variable bindings, as for flows.
        names = known_variable_names if tool.user_id == flow.user_id else frozenset()
        scrubbed = strip_flow_secrets({"data": deepcopy(tool.data)}, known_variable_names=names)
        copies.append(tool_copy(tool.id, tool.action_name, tool.action_description, scrubbed["data"]))
    if copies:
        flow_dict["created_tools"] = copies


async def import_created_tools(
    session: AsyncSession, *, raw_flow: Any, flow: Any, user_id: UUID, overwrite: bool = False
) -> None:
    """Upsert a file's embedded tools into ``flow``'s project and point its rows at them.

    A tool already in the project (same id, else same name) is reused as it is, so an import never overwrites
    its saved values with the file's scrubbed ones; ``overwrite`` (a deployment) replaces it with the copy.
    Otherwise the copy is created, secrets left empty.
    """
    from pydantic import ValidationError

    from langflow.api.v1.schemas.created_tools import CreatedToolCreate

    copies = raw_flow.get("created_tools") if isinstance(raw_flow, dict) else None
    if not isinstance(copies, list) or not copies or flow.folder_id is None:
        return
    remap: dict[str, str] = {}
    for raw in copies:
        try:
            tool_in = CreatedToolCreate.model_validate(raw)
        except ValidationError as exc:
            raise HTTPException(
                status_code=422, detail=f"Invalid created tool in file: {exc.errors()[0]['msg']}"
            ) from exc
        tool = await _project_tool(session, raw.get("id"), flow.folder_id)
        if tool is None:
            tool = (
                await session.exec(
                    select(Flow).where(
                        Flow.folder_id == flow.folder_id,
                        Flow.action_name == tool_in.name,
                        not_(not_created_tool_clause()),
                    )
                )
            ).first()
        if tool is None or overwrite:
            if tool is None or tool.action_name != tool_in.name:
                row_name = await unique_row_name(session, tool_in.name, user_id)
            else:
                row_name = tool.name
            if tool is None:
                tool = Flow(
                    name=row_name,
                    user_id=user_id,
                    folder_id=flow.folder_id,
                    workspace_id=getattr(flow, "workspace_id", None),
                )
            tool.name, tool.user_id = row_name, user_id
            await apply_definition(
                session,
                tool,
                user_id=user_id,
                name=tool_in.name,
                description=tool_in.description,
                node=tool_in.node,
                fields=tool_in.fields,
            )
            session.add(tool)
            await session.flush()
        remap[str(raw.get("id"))] = str(tool.id)
    for row in created_rows(flow.data):
        row["tool_id"] = remap.get(str(row.get("tool_id")), row.get("tool_id"))


async def deploy_created_tools(session: AsyncSession, flows: list[Any], *, user_id: UUID) -> None:
    """Save the tools a deployment carries as its project's tools, replacing the copies of the same name.

    Each flow's ``data["created_tools"]`` holds the copies taken at deploy time, so a deployment changes only
    when it is deployed again. A copy no deployed flow uses stays, as any replacement leaves a project's tools.
    """
    for flow in flows:
        data = flow.data if isinstance(flow.data, dict) else {}
        raw = {"created_tools": data.pop("created_tools", None)}
        await import_created_tools(session, raw_flow=raw, flow=flow, user_id=user_id, overwrite=True)
