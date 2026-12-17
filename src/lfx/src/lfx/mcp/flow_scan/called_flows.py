"""Flows a flow runs through Run Flow: which ones, and what each can do for the flow that runs it."""

from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING, Any

from lfx.mcp.flow_scan.actions import acts
from lfx.mcp.flow_scan.component_roles import (
    ACTS,
    CALLER_INPUT,
    CODE,
    LLM,
    OUTBOUND,
    PRIVATE,
    TRIGGER,
    UNTRUSTED,
    normalize_component_name,
)
from lfx.mcp.flow_scan.credentials import setting
from lfx.mcp.flow_scan.flow_graph import RUN_FLOW_FIELD, TOOLS_FIELD, FlowGraph
from lfx.mcp.flow_scan.flow_nodes import Capabilities, as_dict, as_list, text, with_grouped
from lfx.mcp.flow_scan.sinks import fixed_fetch, sink_kind

if TYPE_CHECKING:
    from lfx.mcp.flow_scan.flow_nodes import FlowNode

_RESULTS = frozenset({"chatoutput", "textoutput", "dataoutput"})


def _run_flow_nodes(flow: dict[str, Any]) -> list[dict[str, Any]]:
    raw_nodes, _ = with_grouped(as_list(as_dict(as_dict(flow).get("data")).get("nodes")), [])
    found = []
    for raw in map(as_dict, raw_nodes):
        data = as_dict(raw.get("data"))
        inner = as_dict(data.get("node"))
        names = (text(data, "type"), text(as_dict(inner.get("metadata")), "component_class_name"))
        if "runflow" in map(normalize_component_name, names):
            found.append(as_dict(inner.get("template")))
    return found


def called_flow_ids(flow: dict[str, Any]) -> list[str]:
    """Ids of the flows a flow runs through Run Flow, read without building its graph."""
    ids = (setting(template, RUN_FLOW_FIELD) for template in _run_flow_nodes(flow))
    return list(dict.fromkeys(child for child in ids if isinstance(child, str) and child))


def unread_runs(flow: dict[str, Any], read: dict[str, Any]) -> bool:
    """A Run Flow whose flow was not read: named only, with an odd id, missing, or running flows of its own."""
    for template in _run_flow_nodes(flow):
        child = setting(template, RUN_FLOW_FIELD)
        if not child and not setting(template, "flow_name_selected"):
            continue  # nothing selected, so it runs nothing
        if not (isinstance(child, str) and child in read and not _run_flow_nodes(read[child])):
            return True
    return False


def flow_capabilities(flow: dict[str, Any], *, code_allowed: bool = True) -> Capabilities:
    """What a flow run through Run Flow does for the flow that runs it.

    Only what its input or its models reach counts: a reader whose text reaches a model or the flow's result; a
    sender or an actor that the input or a model drives (a fetch of a fixed address sends nothing); and the code,
    query, address or recipient its input reaches with no model in between. Code counts where the server runs it.
    """
    graph = FlowGraph(flow)
    models = [node.id for node in graph.with_role(LLM)]
    inputs = [node.id for node in graph.nodes.values() if CALLER_INPUT in node.roles]
    driven, shown = _reach(graph, models, inputs)
    found: set[str] = {LLM} if models else set()
    for node in graph.nodes.values():
        if code_allowed or CODE not in node.roles:
            found |= _adds(graph, node, driven=node.id in driven, shown=node.id in shown)
    return Capabilities(roles=frozenset(found), runs_input=_input_sinks(graph, inputs, code_allowed=code_allowed))


def _reach(graph: FlowGraph, models: list[str], inputs: list[str]) -> tuple[set[str], set[str]]:
    """What the input or a model drives, and what a model or the flow's result shows."""
    tools = {tool.id for model in models for tool in graph.tools_of(model)}
    results = [node.id for node in graph.nodes.values() if node.keys & _RESULTS]
    return graph.downstream_of_any(inputs + models) | tools, _upstream_of(graph, models + results) | tools


def _adds(graph: FlowGraph, node: FlowNode, *, driven: bool, shown: bool) -> set[str]:
    """The calling flow's own message reaches the Chat Input, so that text adds nothing."""
    roles = node.roles - {UNTRUSTED} if {CALLER_INPUT, TRIGGER} & node.roles else node.roles
    found = set(roles & {UNTRUSTED, PRIVATE}) if shown else set()
    if driven and {OUTBOUND, CODE} & roles and not fixed_fetch(graph, node):
        found.add(OUTBOUND)
    if driven and acts(node):
        found.add(ACTS)
    return found


def _upstream_of(graph: FlowGraph, targets: list[str]) -> set[str]:
    seen: set[str] = set()
    queue = deque(targets)
    while queue:
        current = queue.popleft()
        if current not in seen:
            seen.add(current)
            queue.extend(graph.data_sources(current))
    return seen


def _input_sinks(graph: FlowGraph, inputs: list[str], *, code_allowed: bool) -> frozenset[str]:
    """What the flow does with its input before any model or person sees it: run it, query with it, send to it."""
    kinds: set[str] = set()
    seen: set[str] = set()
    queue = deque(inputs)
    while queue:
        current = queue.popleft()
        if current not in seen:
            seen.add(current)
            queue.extend(_sink_step(graph, current, kinds))
    return frozenset(kind for kind in kinds if kind and (code_allowed or kind != "code"))


def _sink_step(graph: FlowGraph, node_id: str, kinds: set[str]) -> list[str]:
    """Record what each field fed by the node does with its text; go on past anything but a model or a person."""
    onward = []
    for edge in graph.outbound(node_id):
        target = graph.nodes.get(edge.target)
        if target is None or edge.field_name == TOOLS_FIELD:
            continue
        kinds.add(sink_kind(target, edge.field_name))
        if LLM not in target.roles and not graph.is_gate(target.id):
            onward.append(target.id)
    return onward
