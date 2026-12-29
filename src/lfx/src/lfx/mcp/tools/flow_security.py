"""Security scan of a flow: the tool, the review prompt and the checklist resource.

The tool only reads. It returns findings with fixes; the agent offers them, and
changes the flow with the other tools only after the person agrees.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any
from urllib.parse import quote

import httpx
from pydantic import Field

from lfx.mcp.flow_scan.called_flows import called_flow_ids
from lfx.mcp.flow_scan.checklist import CHECKLIST, review_prompt
from lfx.mcp.flow_scan.flow_nodes import mcp_server_names
from lfx.mcp.flow_scan.scanner import scan_flow
from lfx.mcp.server import _get_client, _tracked, mcp
from lfx.mcp.tool_meta import tool_kwargs
from lfx.mcp.tools._common import FLOW_HINTS, ToolInputError, call_api, require_uuid

CHECKLIST_URI = "langflow://security/checklist"
_MAX_CALLED_FLOWS = 10
_MAX_SERVERS = 10
_SHARE_LEVELS = ("read", "execute", "write", "admin")


async def _read_if_available(path: str) -> Any:
    """Server facts that sharpen the scan; the scan still runs when they cannot be read."""
    try:
        return await _get_client().get(path)
    except (RuntimeError, ValueError, httpx.HTTPError):
        return None


async def _project_auth(flow: dict[str, Any]) -> str | None:
    """How MCP and A2A callers of the flow's project authenticate.

    ``None`` when the project cannot be read; ``unset`` when it sets nothing, which MCP treats as needing the
    owner's key and A2A as open.
    """
    if not (flow.get("mcp_enabled") or flow.get("a2a_enabled")):
        return None
    folder_id = flow.get("folder_id")
    if not isinstance(folder_id, str):
        return "unset"
    project = await _read_if_available(f"/mcp/project/{folder_id}")
    if not isinstance(project, dict):
        return None
    settings = project.get("auth_settings")
    auth_type = settings.get("auth_type") if isinstance(settings, dict) else None
    return str(auth_type) if auth_type else "unset"


async def _public_share(flow: dict[str, Any], flow_id: str) -> tuple[str | None, bool]:
    """The widest level among the flow's public shares, and whether one was created after the flow last changed.

    Unpublishing changes the flow, so a share newer than the flow's last change is still in force.
    """
    shares = await _read_if_available(f"/authz/shares?resource_type=flow&resource_id={flow_id}&scope=public")
    rows = [share for share in _as_rows(shares) if share.get("scope") == "public"]
    levels = [share.get("permission_level") for share in rows]
    known = [level for level in _SHARE_LEVELS if level in levels]
    return (known[-1] if known else None), _created_after(rows, _moment(flow.get("updated_at")))


def _as_rows(value: Any) -> list[dict[str, Any]]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _created_after(rows: list[dict[str, Any]], changed: datetime | None) -> bool:
    """A share created after the flow's last change; Langflow reports that change to the second, so allow one."""
    if changed is None:
        return False
    after = changed + timedelta(seconds=1)
    return any((_moment(row.get("created_at")) or changed) >= after for row in rows)


def _moment(value: Any) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _flow_path(child: str) -> str | None:
    """The request path for a child flow id, or ``None`` when it is not a UUID."""
    try:
        return f"/flows/{require_uuid(child, 'flow_id_selected')}"
    except ToolInputError:
        return None


async def _mcp_servers(flow: dict[str, Any]) -> dict[str, Any]:
    """The saved settings of each MCP server the flow names, credentials masked; ``None`` for one not readable."""
    names = mcp_server_names(flow)[:_MAX_SERVERS]
    read = await asyncio.gather(*(_read_if_available(f"/api/v2/mcp/servers/{quote(name, safe='')}") for name in names))
    return {name: config if isinstance(config, dict) else None for name, config in zip(names, read, strict=True)}


async def _called_flows(flow: dict[str, Any]) -> dict[str, Any]:
    """The flows this one runs through Run Flow, read so their components count; some may not be readable."""
    paths = {child: _flow_path(child) for child in called_flow_ids(flow)}
    children = [(child, path) for child, path in paths.items() if path][:_MAX_CALLED_FLOWS]
    read = await asyncio.gather(*(_read_if_available(path) for _, path in children))
    return {child: data for (child, _), data in zip(children, read, strict=True) if isinstance(data, dict)}


@mcp.tool(**tool_kwargs("scan_flow_security"))
@_tracked
async def scan_flow_security(flow_id: str) -> dict[str, Any]:
    """Scan a flow for security and privacy risks and return findings with fixes. Changes nothing.

    Checks prompt-injection paths (a model that reads untrusted content, sees private
    data and can send data out), agent tools that act without approval, model output
    used as code, SQL or URLs, code execution, keys and personal data typed into the
    flow, risky URLs, public exposure, shared chat memory, and the server's version.
    Show the findings to the person and offer the fixes; apply none until they agree.
    The security_review prompt and the langflow://security/checklist resource hold the
    full review steps.

    Args:
        flow_id: The flow's UUID (get_open_flows gives the flow on the person's screen).
    """
    flow_id = require_uuid(flow_id, "flow_id")
    flow, version_info, config = await asyncio.gather(
        call_api(_get_client().get(f"/flows/{flow_id}"), FLOW_HINTS),
        _read_if_available("/version"),
        _read_if_available("/config"),
    )
    version = version_info.get("version") if isinstance(version_info, dict) else None
    project_auth, (public_share, share_in_force), called, servers = await asyncio.gather(
        _project_auth(flow), _public_share(flow, flow_id), _called_flows(flow), _mcp_servers(flow)
    )
    # The scan is CPU-bound; over the HTTP endpoint it would otherwise hold the Langflow server's event loop.
    return await asyncio.to_thread(
        scan_flow,
        flow,
        version=version,
        config=config if isinstance(config, dict) else None,
        project_auth=project_auth,
        public_share=public_share,
        share_in_force=share_in_force,
        called_flows=called,
        mcp_servers=servers,
    )


@mcp.prompt(
    name="security_review",
    title="Security review of a flow",
    description="Scan a flow for security and privacy risks, review its prompts, and suggest fixes.",
)
def security_review(
    flow_id: Annotated[str, Field(description="The flow's UUID; leave empty to use the flow open on screen")] = "",
) -> str:
    return review_prompt(flow_id)


@mcp.resource(
    CHECKLIST_URI,
    name="security_checklist",
    title="Flow security checklist",
    description="What to check in a Langflow flow's prompts and settings, and how to fix each risk.",
    mime_type="text/markdown",
)
def security_checklist() -> str:
    return CHECKLIST
