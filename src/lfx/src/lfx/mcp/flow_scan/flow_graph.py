"""A read-only view of a flow's graph for the security scan.

It tolerates what saved flows really contain: notes, edges whose handles are only
the ``œ``-quoted strings of older versions, missing or wrongly typed fields, cycles,
edges that point at nodes that are gone, grouped components whose connections run
through the group's proxy handles, and Notify / Listen pairs that pass data
without an edge.
"""

from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from lfx.mcp.flow_scan.component_roles import ACTS, AGENT, HITL, LLM, OUTBOUND, TRIGGER
from lfx.mcp.flow_scan.flow_nodes import (
    MAX_GROUP_DEPTH,
    Capabilities,
    FlowNode,
    as_dict,
    as_list,
    last_inner_node,
    named_outputs,
    note_text,
    parse_node,
    text,
    with_grouped,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

TOOLS_FIELD = "tools"
_KEYLESS_KINDS = (("mcp_enabled", "MCP tool"), ("a2a_enabled", "A2A agent"))
_TASK_AGENT_FIELDS = frozenset({"agent", "manager_agent"})
RUN_FLOW_FIELD = "flow_id_selected"
_LOOPS = frozenset({"loop"})
_LOOP_DONE = "loopdone"


@dataclass(frozen=True)
class FlowEdge:
    source: str
    target: str
    field_name: str
    output: str


def _handle(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.startswith("{"):
        try:
            parsed = json.loads(raw.replace("œ", '"'))
        except (ValueError, RecursionError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _handles(raw: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    data = as_dict(raw.get("data"))
    source = _handle(data.get("sourceHandle")) or _handle(raw.get("sourceHandle"))
    return source, _handle(data.get("targetHandle")) or _handle(raw.get("targetHandle"))


class FlowGraph:
    """Nodes, edges and reachability of one flow."""

    def __init__(
        self,
        flow: dict[str, Any],
        called: dict[str, Capabilities] | None = None,
        mcp_servers: dict[str, Any] | None = None,
    ) -> None:
        """``called`` maps the id of a flow this one runs through Run Flow to what that flow does for it.

        ``mcp_servers`` maps an MCP server's name to its saved settings.
        """
        self.flow = as_dict(flow)
        data = as_dict(self.flow.get("data"))
        raw_nodes, raw_edges = with_grouped(as_list(data.get("nodes")), as_list(data.get("edges")))
        self.nodes: dict[str, FlowNode] = {}
        self._groups: dict[str, tuple[dict[str, tuple[str, str]], str]] = {}
        self._hub_tools: dict[str, list[str]] = {}
        self._hub_agents: dict[str, list[str]] = {}
        self.notes = [found for found in map(note_text, raw_nodes) if found]
        self._add_nodes(raw_nodes, mcp_servers or {})
        self._merge_called(called or {})
        self._gates = {node_id for node_id, node in self.nodes.items() if HITL in node.roles}
        self.edges: list[FlowEdge] = []
        self._inbound: dict[str, list[FlowEdge]] = {node_id: [] for node_id in self.nodes}
        self._outbound: dict[str, list[FlowEdge]] = {node_id: [] for node_id in self.nodes}
        self._feedback: list[tuple[str, str]] = []
        self._add_edges(list(map(self._parse_edge, raw_edges)))
        self._add_edges(list(self._implicit_edges()))
        self._mark_tool_users()

    def _add_nodes(self, raw_nodes: list[Any], servers: dict[str, Any]) -> None:
        for raw in raw_nodes:
            node = parse_node(raw, servers)
            if node is None:
                continue
            self.nodes[node.id] = node
            if node.is_group:
                self._groups[node.id] = (named_outputs(raw), last_inner_node(raw))

    def _merge_called(self, called: dict[str, Capabilities]) -> None:
        """A Run Flow node does what the flow it runs does for it; one with no flow selected runs nothing."""
        for node_id, node in list(self.nodes.items()):
            if "runflow" not in node.keys:
                continue
            child = node.value(RUN_FLOW_FIELD)
            if isinstance(child, str) and child in called:
                found = called[child]
                roles = (node.roles - {OUTBOUND, ACTS}) | found.roles
                self.nodes[node_id] = replace(node, roles=roles, runs_input=found.runs_input)
            elif not child and not node.value("flow_name_selected"):
                self.nodes[node_id] = replace(node, roles=node.roles - {OUTBOUND, ACTS})

    def _add_edges(self, edges: list[FlowEdge | None]) -> None:
        for edge in edges:
            if edge is not None:
                self.edges.append(edge)
                self._inbound.setdefault(edge.target, []).append(edge)
                self._outbound.setdefault(edge.source, []).append(edge)

    def _parse_edge(self, raw: Any) -> FlowEdge | None:
        """An edge between two components; one that touches a group is rewired to the component inside."""
        if not isinstance(raw, dict):
            return None
        source_handle, target_handle = _handles(raw)
        field_name = text(target_handle, "fieldName")
        edge = FlowEdge(text(raw, "source"), text(raw, "target"), field_name, text(source_handle, "name"))
        edge = self._through_groups(edge, as_dict(target_handle.get("proxy")))
        if not field_name and target_handle.get("name") and self._is_loop(edge.target):
            self._feedback.append((edge.source, edge.target))
            return None
        if edge.field_name == "in_tools" and self.is_hub(edge.target):
            edge = replace(edge, field_name=TOOLS_FIELD)
        return edge if edge.source in self.nodes and edge.target in self.nodes else None

    def _through_groups(self, edge: FlowEdge, proxy: dict[str, Any]) -> FlowEdge:
        """Follow proxies down to the component inside, through groups inside groups too."""
        for _ in range(MAX_GROUP_DEPTH):
            if edge.target in self._groups and proxy.get("id"):
                edge = replace(edge, target=str(proxy["id"]), field_name=text(proxy, "field") or edge.field_name)
                inner = self.nodes.get(edge.target)
                proxy = as_dict(as_dict(inner.field(edge.field_name) if inner else None).get("proxy"))
            elif edge.source in self._groups:
                named, last = self._groups[edge.source]
                source, output = named.get(edge.output, (last, edge.output))
                edge = replace(edge, source=source, output=output)
            else:
                break
        return edge

    def _is_loop(self, node_id: str) -> bool:
        node = self.nodes.get(node_id)
        return node is not None and bool(node.keys & _LOOPS)

    def _implicit_edges(self) -> list[FlowEdge]:
        return self._context_edges() + self._task_edges() + self._loop_edges()

    def _loop_edges(self) -> list[FlowEdge]:
        """What a Loop's body hands back reaches only what reads the finished list, not the next item.

        One stand-in per loop carries it, so many feedback edges and many readers cost one edge each.
        """
        found: list[FlowEdge] = []
        for loop_id, sources in _by_loop(self._feedback).items():
            done = [edge for edge in self._outbound.get(loop_id, []) if edge.output == "done"]
            if not done:
                continue
            loop = self.nodes[loop_id]
            hub = replace(loop, id=f"{loop_id}:done", ref_id=loop_id, roles=frozenset(), keys=frozenset({_LOOP_DONE}))
            self.nodes[hub.id] = replace(hub, key=_LOOP_DONE, template={}, tool_actions=(), edited=False)
            found += [FlowEdge(source, hub.id, "", "item") for source in sources if source in self.nodes]
            found += [FlowEdge(hub.id, edge.target, edge.field_name, edge.output) for edge in done]
        return found

    def _task_edges(self) -> list[FlowEdge]:
        """A CrewAI task is handed to the agent it names, so the task's text reaches that agent."""
        return [
            FlowEdge(source=edge.target, target=edge.source, field_name="task", output="task")
            for edge in self.edges
            if edge.field_name in _TASK_AGENT_FIELDS and AGENT in self.nodes[edge.source].roles
        ]

    def _context_edges(self) -> list[FlowEdge]:
        """Notify stores data under a key that Listen reads back: data moves without an edge on the canvas.

        Each key gets one hub, so many writers and readers of one key cost one edge each, not one per pair.
        """
        keys: dict[str, tuple[list[str], list[str]]] = {}
        for node in self.nodes.values():
            key = node.value("context_key")
            side = 0 if "notify" in node.keys else 1 if "listen" in node.keys else None
            if isinstance(key, str) and side is not None:
                keys.setdefault(key, ([], []))[side].append(node.id)
        edges = []
        for key, (writers, readers) in keys.items():
            hub = f"context:{key}"
            edges += [
                FlowEdge(source=writer, target=hub, field_name="context_key", output="result") for writer in writers
            ]
            edges += [
                FlowEdge(source=hub, target=reader, field_name="context_key", output="data") for reader in readers
            ]
        return edges

    def _mark_tool_users(self) -> None:
        """A component handed tools decides which to call: it is an agent driven by a model, whatever its name."""
        for node_id in {edge.target for edge in self.edges if edge.field_name == TOOLS_FIELD}:
            node = self.nodes[node_id]
            if not {AGENT, LLM} <= node.roles and not self.is_hub(node_id):
                self.nodes[node_id] = replace(node, roles=node.roles | {AGENT, LLM})

    @property
    def flow_id(self) -> str:
        return str(self.flow.get("id") or "")

    @property
    def flow_name(self) -> str:
        return str(self.flow.get("name") or "")

    def with_role(self, role: str) -> list[FlowNode]:
        return [node for node in self.nodes.values() if role in node.roles]

    def is_gate(self, node_id: str) -> bool:
        """A Human Input step: data reaches it, but a person decides what goes on."""
        return node_id in self._gates

    def inbound(self, node_id: str, field_name: str | None = None) -> list[FlowEdge]:
        edges = self._inbound.get(node_id, [])
        return [edge for edge in edges if field_name is None or edge.field_name == field_name]

    def outbound(self, node_id: str) -> list[FlowEdge]:
        return list(self._outbound.get(node_id, []))

    def data_targets(self, node_id: str) -> list[str]:
        return [edge.target for edge in self._outbound.get(node_id, []) if edge.field_name != TOOLS_FIELD]

    def data_sources(self, node_id: str) -> list[str]:
        return [edge.source for edge in self._inbound.get(node_id, []) if edge.field_name != TOOLS_FIELD]

    def is_hub(self, node_id: str) -> bool:
        """ToolGuard Policies: it hands the tools it wraps on to the agents it feeds, and calls none itself."""
        node = self.nodes.get(node_id)
        return node is not None and "policies" in node.keys

    def tool_steps(self, node_id: str) -> list[str]:
        """Where a tool's output goes first: its agents, or the Policies node that wraps it."""
        return list(
            dict.fromkeys(edge.target for edge in self._outbound.get(node_id, []) if edge.field_name == TOOLS_FIELD)
        )

    def tools_of(self, node_id: str) -> list[FlowNode]:
        """The tools an agent can call, those wrapped by Policies included."""
        return [self.nodes[found] for found in self._through_hubs(node_id, self._tool_sources, self._hub_tools)]

    def tool_consumers(self, node_id: str) -> list[FlowNode]:
        """The agents that use this node as a tool, through Policies too."""
        return [self.nodes[found] for found in self._through_hubs(node_id, self.tool_steps, self._hub_agents)]

    def _tool_sources(self, node_id: str) -> list[str]:
        return list(dict.fromkeys(edge.source for edge in self.inbound(node_id, TOOLS_FIELD)))

    def _through_hubs(self, node_id: str, step: Callable[[str], list[str]], memo: dict[str, list[str]]) -> list[str]:
        found: dict[str, None] = {}
        for current in step(node_id):
            found.update(dict.fromkeys(self._hub_closure(current, step, memo) if self.is_hub(current) else [current]))
        return list(found)

    def _hub_closure(self, hub: str, step: Callable[[str], list[str]], memo: dict[str, list[str]]) -> list[str]:
        """What a Policies node leads to through other Policies nodes; a walk, so a long chain cannot recurse."""
        if hub not in memo:
            found: dict[str, None] = {}
            seen, stack = {hub}, list(step(hub))
            while stack:
                current = stack.pop()
                if current in seen:
                    continue
                seen.add(current)
                if not self.is_hub(current):
                    found[current] = None
                elif current in memo:
                    found.update(dict.fromkeys(memo[current]))
                else:
                    stack.extend(step(current))
            memo[hub] = list(found)
        return memo[hub]

    def used_as_tool(self, node_id: str) -> bool:
        return any(edge.field_name == TOOLS_FIELD for edge in self._outbound.get(node_id, []))

    def downstream_of_any(self, sources: Iterable[str]) -> set[str]:
        """Nodes that some source's output reaches as data: one walk for all sources together."""
        seen: set[str] = set()
        queue = deque(target for source in sources for target in self.data_targets(source))
        while queue:
            current = queue.popleft()
            if current in seen:
                continue
            seen.add(current)
            if current not in self._gates:
                queue.extend(self.data_targets(current))
        return seen

    @property
    def published(self) -> bool:
        return text(self.flow, "access_type").upper() == "PUBLIC"

    def exposure(self, *, public: bool | None = None, mcp_open: bool = False, a2a_open: bool = False) -> list[str]:
        """Who besides the owner can send input to this flow.

        ``public`` says whether its direct link runs it, when a public share decides that rather than the access
        setting. MCP and A2A callers need the owner's key unless the caller says the project lets them in without one.
        """
        found = ["public link"] if (self.published if public is None else public) else []
        found += self._trigger_kinds()
        opened = {"mcp_enabled": mcp_open, "a2a_enabled": a2a_open}
        found += [kind for setting, kind in _KEYLESS_KINDS if self.flow.get(setting) and opened[setting]]
        return found

    def _trigger_kinds(self) -> list[str]:
        # The classic Webhook component; an Inbound Webhook Trigger delivers events, each in its own session.
        webhooks = [node for node in self.with_role(TRIGGER) if node.key == "webhook"]
        others = len(self.with_role(TRIGGER)) - len(webhooks)
        return [
            kind
            for kind, present in (("webhook", self.flow.get("webhook") or webhooks), ("external event trigger", others))
            if present
        ]


def _by_loop(feedback: list[tuple[str, str]]) -> dict[str, list[str]]:
    found: dict[str, dict[str, None]] = {}
    for source, loop in feedback:
        found.setdefault(loop, {})[source] = None
    return {loop: list(sources) for loop, sources in found.items()}
