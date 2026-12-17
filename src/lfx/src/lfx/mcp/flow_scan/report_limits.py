"""What the scan could not see, and what it assumed, for the report's ``limits``."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.mcp.flow_scan.called_flows import unread_runs
from lfx.mcp.flow_scan.component_roles import CODE_KEYS, MCP, PRIVATE, verb_of
from lfx.mcp.flow_scan.context import FLOW_CALLERS, langflow_version, version_unmapped
from lfx.mcp.flow_scan.findings import name_list
from lfx.mcp.flow_scan.flow_nodes import as_dict, public_data_server, text

if TYPE_CHECKING:
    from lfx.mcp.flow_scan.context import ScanContext
    from lfx.mcp.flow_scan.masking import Masker

LIMITS = (
    "Static scan of the saved flow: it does not run the flow, read the data it fetches, or inspect the services "
    "and MCP servers it calls.",
    "Prompt injection has no complete fix; a clean scan lowers the risk but does not prove a flow safe.",
    "Server checks read only the version and the public settings; reverse proxy, network and database setup are "
    "not visible.",
    "Chat Output is not counted as a way out, yet the Playground shows images from remote URLs in markdown "
    "answers, so a model can leak data in an image link.",
)


def _refusals(ctx: ScanContext, masker: Masker) -> list[str]:
    """One line per component and reason, naming the callers Langflow turns away."""
    grouped: dict[tuple[str, str], list[str]] = {}
    for kind, (node, reason) in ctx.refused.items():
        grouped.setdefault((node.name, reason), []).append(kind)
    return [
        f"Langflow refuses to run this flow for {', '.join(kinds)} because {masker.text(name)} {reason}; "
        "the findings cover the runs it does start."
        for (name, reason), kinds in grouped.items()
    ]


def _server(ctx: ScanContext, version: str | None, config: dict[str, Any] | None) -> list[str]:
    found = []
    if version_unmapped(version):
        found.append(
            "The server reports a langflow-base version (0.x), which does not map to a Langflow release, so known "
            "Langflow vulnerabilities were not checked."
        )
    elif langflow_version(version) is None:
        found.append("The server version is unknown, so known Langflow vulnerabilities were not checked.")
    if config is None:
        found.append("The server's settings could not be read; the scan assumes custom components and A2A are on.")
    elif config.get("custom_component_admin_only") is True and any(
        n.keys & CODE_KEYS for n in ctx.graph.nodes.values()
    ):
        found.append(
            "On this server only administrators can run code components; the code findings assume the flow's owner "
            "is one."
        )
    return found


def _reach(ctx: ScanContext, project_auth: str | None, called: dict[str, Any]) -> list[str]:
    graph, found = ctx.graph, _callers(ctx, project_auth)
    by_name = any(node.keys & (FLOW_CALLERS - {"runflow"}) for node in graph.nodes.values())
    if by_name or unread_runs(graph.flow, called):
        found.append("Some flows this one calls could not be read, so what they do was not counted; scan them too.")
    if graph.flow.get("endpoint_name"):
        found.append(
            "Runs through the API with your key count as your own; if your app passes its users' text to this "
            "flow, treat that text as untrusted input."
        )
    return found


def _callers(ctx: ScanContext, project_auth: str | None) -> list[str]:
    graph, found = ctx.graph, []
    if (graph.flow.get("mcp_enabled") or graph.flow.get("a2a_enabled")) and project_auth is None:
        found.append(
            "The project's MCP authentication could not be read, so MCP and A2A callers were treated as holding "
            "the owner's key."
        )
    if "A2A agent" in ctx.exposure and not graph.published and ctx.version_below("1.13.4") is not True:
        found.append(
            "If this flow was published and later unpublished, Langflow turns away A2A callers without a key "
            "too; the scan cannot tell, so it counted them."
        )
    return found


def _unread_mcp_settings(ctx: ScanContext, masker: Masker, unread: set[str]) -> list[str]:
    """Servers whose saved settings could not be read: the scan cannot tell whether they sign in to an account."""
    names = sorted(
        {
            name
            for node in ctx.graph.with_role(MCP)
            if (name := text(as_dict(node.value("mcp_server")), "name")) in unread
            and PRIVATE not in node.roles
            and not public_data_server(node.template, {})
            and any(verb_of(str(row.get("name") or "")) == "read" for row in node.tool_actions)
        }
    )
    if not names:
        return []
    return [
        f"The saved settings of MCP server {name_list(masker.text(name) for name in names)} could not be read; "
        "if it signs in to an account, what it reads is private data the scan did not count."
    ]


def report_limits(
    ctx: ScanContext,
    masker: Masker,
    *,
    version: str | None,
    config: dict[str, Any] | None,
    project_auth: str | None,
    called: dict[str, Any],
    failed: list[str],
    unread_servers: list[str] | None = None,
) -> list[str]:
    limits = [*LIMITS, *_refusals(ctx, masker), *_server(ctx, version, config), *_reach(ctx, project_auth, called)]
    limits += _unread_mcp_settings(ctx, masker, set(unread_servers or []))
    if ctx.link.share_unknown:
        limits.append(
            "This private flow has a public share. Langflow stops honoring a share only when a published flow is "
            "unpublished, so unless that happened, anyone with the link can run and read the flow; the scan cannot "
            "tell which, so check the flow's sharing."
        )
    if failed:
        limits.append(f"These checks failed on this flow and were skipped: {', '.join(failed)}.")
    return limits
