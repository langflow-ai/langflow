"""What every rule of the flow scan can read: the graph, who can reach the flow, and the server."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from packaging.version import InvalidVersion, Version

from lfx.mcp.flow_scan.component_roles import CODE_KEYS, HITL, MCP
from lfx.utils.flow_validation import (
    API_REQUEST_DESTINATION_FIELDS,
    _is_mcp_server_field,
    _mcp_configs_in_field_value,
    _selects_mcp_stdio_transport,
)

if TYPE_CHECKING:
    from lfx.mcp.flow_scan.flow_graph import FlowGraph, FlowNode

# Callers who need no key: anyone with the link, and MCP or A2A clients of a project left open.
ANONYMOUS = ("public link", "MCP tool", "A2A agent")
# For each way in without a key: since when Langflow refuses a flow that runs code, another flow or a custom
# component, and since when such a run is a stand-in user without the owner's credentials, files and stores.
_VISITOR_GUARDS = {
    "public link": (Version("1.10.1"), Version("1.12.0")),
    "A2A agent": (Version("1.11.2"), Version("1.12.0")),
    "MCP tool": (Version("1.11.5"), Version("1.11.5")),
}
_STDIO_REFUSED_FROM = Version("1.11.5")
_DYNAMIC_REQUESTS_REFUSED_FROM = Version("1.13.3")
# A webhook or an MCP call cannot pause for a person, so it is refused a flow that asks for one.
_PAUSES_REFUSED_FROM = Version("1.11.0")
_SHARES_DECIDE_FROM = Version("1.12.0")
_SHARES_REVOCABLE_FROM = Version("1.13.4")
_SHARE_RUNS = frozenset({"execute", "write", "admin"})
_PAUSING_CALLERS = ("webhook", "MCP tool")
FLOW_CALLERS = frozenset({"runflow", "subflow", "flowtool"})


def _parse(text: Any) -> Version | None:
    try:
        return Version(str(text or "").strip().lstrip("v"))
    except InvalidVersion:
        return None


def version_unmapped(text: Any) -> bool:
    """A 0.x version: a langflow-base-only install numbers its releases apart from Langflow's."""
    parsed = _parse(text)
    return parsed is not None and parsed.major == 0


def langflow_version(text: Any) -> Version | None:
    """The Langflow version a server reports, or ``None`` when it reports none that maps to a Langflow release."""
    parsed = _parse(text)
    return None if parsed is None or parsed.major == 0 else parsed


def _stdio_server(node: FlowNode) -> bool:
    """A component that starts a local MCP server, read the way Langflow's own gate reads its settings."""
    return "mcpstdio" in node.keys or any(
        isinstance(field, dict)
        and _is_mcp_server_field(name, field)
        and any(_selects_mcp_stdio_transport(config) for config in _mcp_configs_in_field_value(field.get("value")))
        for name, field in node.template.items()
    )


def _dynamic_request(graph: FlowGraph, node: FlowNode) -> bool:
    if "apirequest" not in node.keys:
        return False
    connected = any(edge.field_name in API_REQUEST_DESTINATION_FIELDS for edge in graph.inbound(node.id))
    return node.tool_mode or graph.used_as_tool(node.id) or connected


def _refused_because(graph: FlowGraph, node: FlowNode, version: Version) -> str:
    if node.keys & CODE_KEYS:
        return "runs code"
    if "custom" in node.keys:
        return "is a custom component"
    if node.keys & FLOW_CALLERS:
        return "calls another flow"
    if version >= _STDIO_REFUSED_FROM and MCP in node.roles and _stdio_server(node):
        return "starts a local MCP server"
    if version >= _DYNAMIC_REQUESTS_REFUSED_FROM and _dynamic_request(graph, node):
        return "takes its address from an agent or a connection"
    return ""


def _visitor_refusal(graph: FlowGraph, version: Version) -> tuple[FlowNode, str] | None:
    for node in graph.nodes.values():
        reason = _refused_because(graph, node, version)
        if reason:
            return node, reason
    return None


def _pause(graph: FlowGraph) -> FlowNode | None:
    """A Human Input step that feeds something, or a tool action that waits for approval."""
    for node in graph.nodes.values():
        if HITL in node.roles and graph.outbound(node.id):
            return node
        if any(action.get("approval_actions") for action in node.tool_actions):
            return node
    return None


def refusals(graph: FlowGraph, exposure: list[str], version: Version | None) -> dict[str, tuple[FlowNode, str]]:
    """The callers Langflow turns away from this flow, each with the component that causes it and why."""
    if version is None:
        return {}
    visitor = _visitor_refusal(graph, version)
    pause = _pause(graph) if version >= _PAUSES_REFUSED_FROM else None
    found: dict[str, tuple[FlowNode, str]] = {}
    for kind in exposure:
        guard = _VISITOR_GUARDS.get(kind)
        if guard and version >= guard[0] and visitor:
            found[kind] = visitor
        elif kind in _PAUSING_CALLERS and pause:
            found[kind] = (pause, "pauses for a person to approve or answer")
    return found


@dataclass(frozen=True)
class DirectLink:
    """What anyone with the flow's link can do, and whether a public share leaves that open."""

    reads: bool
    runs: bool
    share_unknown: bool = False


def direct_link(
    *, published: bool, share: str | None, version: Version | None, share_in_force: bool = False
) -> DirectLink:
    """From 1.12.0 a public share decides what the link allows while it is in force, whatever the access setting says.

    From 1.13.4 unpublishing suppresses the share without deleting it, so on a private flow it may be off, unless it
    was created after the flow's last change.
    """
    if share is None or (version is not None and version < _SHARES_DECIDE_FROM):
        return DirectLink(reads=published, runs=published)
    if published or share_in_force or (version is not None and version < _SHARES_REVOCABLE_FROM):
        return DirectLink(reads=True, runs=share in _SHARE_RUNS)  # every share level lets the link read
    return DirectLink(reads=False, runs=False, share_unknown=True)


@dataclass
class ScanContext:
    graph: FlowGraph
    exposure: list[str]
    version: Version | None = None
    config: dict[str, Any] = field(default_factory=dict)
    link: DirectLink = field(default_factory=lambda: DirectLink(reads=False, runs=False))
    # Callers Langflow turns away from this flow; they reach nothing.
    refused: dict[str, tuple[FlowNode, str]] = field(default_factory=dict)
    # Work several rules share, such as which model reads and sends what, computed once per scan.
    cache: dict[str, Any] = field(default_factory=dict)

    @property
    def reachable(self) -> list[str]:
        """The callers who can start a run."""
        return [kind for kind in self.exposure if kind not in self.refused]

    @property
    def exposed(self) -> bool:
        """Someone other than the flow's owner can start a run."""
        return bool(self.reachable)

    @property
    def anonymous(self) -> bool:
        """People without the owner's key can start a run."""
        return any(kind in ANONYMOUS for kind in self.reachable)

    @property
    def keyed_outside_input(self) -> bool:
        """Content from outside starts runs that hold the owner's key: a webhook or an event trigger."""
        return any(kind not in ANONYMOUS for kind in self.reachable)

    @property
    def sandboxed(self) -> bool:
        """Every run without a key is a stand-in user, without the owner's credentials, files and stores."""
        visitors = [kind for kind in self.reachable if kind in ANONYMOUS]
        return self.version is not None and all(self.version >= _VISITOR_GUARDS[kind][1] for kind in visitors)

    @property
    def visitor_code_swapped(self) -> bool:
        """Every run without a key runs the server's own component code, so edits made for the flow do not run."""
        visitors = [kind for kind in self.reachable if kind in ANONYMOUS]
        return self.version is not None and all(self.version >= _VISITOR_GUARDS[kind][0] for kind in visitors)

    @property
    def code_allowed(self) -> bool:
        """The server runs code components and edited code; with custom components off it refuses both."""
        return self.config.get("allow_custom_components") is not False

    @property
    def saved_code_runs(self) -> bool:
        """Runs started with the owner's key run each component's saved code (custom components allowed)."""
        return self.code_allowed

    def version_below(self, floor: str) -> bool | None:
        """Whether the server is older than ``floor``; ``None`` when the version is unknown."""
        return None if self.version is None else self.version < Version(floor)
