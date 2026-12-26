"""What each model reads, sees and can send, in runs the owner starts and in runs started without a key.

A model reads what reaches it as data, what the models before it fetched with their
tools, and what reaches its tools, sub-agents included; it can send through its own
tools, through what its output reaches, and through the tools of the models after it.
A Human Input step stops what passes it from being sent or run without a person, but
a model after it still reads the text. A run started without a key (a public link,
an open MCP or A2A project) carries the caller's text but, on servers that make it a
stand-in user, none of the owner's credentials, files or stores, so its legs leave out
the components that need the owner.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from lfx.mcp.flow_scan.actions import approval_gated
from lfx.mcp.flow_scan.component_roles import CALLER_INPUT, CODE, LLM, OUTBOUND, PRIVATE, TRIGGER, UNTRUSTED
from lfx.mcp.flow_scan.credentials import needs_owner
from lfx.mcp.flow_scan.reach import labels_at, spread

if TYPE_CHECKING:
    from collections.abc import Callable

    from lfx.mcp.flow_scan.context import ScanContext
    from lfx.mcp.flow_scan.flow_graph import FlowGraph, FlowNode
    from lfx.mcp.flow_scan.reach import Labels, State

_UNTRUSTED_KINDS = ("caller", "trigger", "outside", "outside_owner")
_OWNER_READS = ("trigger", "outside", "outside_owner")
_VISITOR_READS = ("caller", "outside")
_OWNER_PRIVATE = ("private", "private_owner")
_OWNER_SENDS = ("send", "send_owner")
SMART_TRANSFORM = frozenset({"smarttransform", "lambdafilter"})
SMART_TRANSFORM_FIX = "1.10.3"


@dataclass(frozen=True)
class Legs:
    untrusted: tuple[FlowNode, ...]
    private: tuple[FlowNode, ...]
    outbound: tuple[FlowNode, ...]

    @property
    def complete(self) -> bool:
        return bool(self.untrusted and self.private and self.outbound)


@dataclass(frozen=True)
class ModelLegs:
    owner: Legs
    # ``None`` when nobody without a key can start a run of the flow.
    visitor: Legs | None


def is_untrusted(ctx: ScanContext, node: FlowNode) -> bool:
    """Outside text counts only while its senders can start a run.

    A caller's message needs visitors; what a webhook or a trigger delivers needs that channel.
    """
    if UNTRUSTED not in node.roles:
        return False
    if CALLER_INPUT in node.roles:
        return ctx.anonymous
    if TRIGGER in node.roles:
        return ("webhook" if node.key == "webhook" else "external event trigger") in ctx.reachable
    return True


def owner_only(ctx: ScanContext, node: FlowNode) -> bool:
    """Runs without a key on this server cannot use the component: it needs what only the owner has."""
    cache = ctx.cache.setdefault("owner_only", {})
    if node.id not in cache:
        cache[node.id] = ctx.sandboxed and needs_owner(node)
    return cache[node.id]


def smart_transform_old_code(node: FlowNode) -> bool:
    """Code saved before Smart Transform restricted its builtins: it still runs while saved code runs."""
    code = str(node.value("code", "") or "")
    return "eval(" in code and "safe_builtins" not in code


def smart_transform_unrestricted(ctx: ScanContext, node: FlowNode) -> bool:
    """Smart Transform runs its generated code with full Python: saved old code, or a server before 1.10.3."""
    return smart_transform_old_code(node) or ctx.version_below(SMART_TRANSFORM_FIX) is True


def callers_approve(ctx: ScanContext) -> bool:
    """An A2A caller's next message answers a pause, so approvals and Human Input steps stop nothing it asks for."""
    return "A2A agent" in ctx.reachable


def can_send(ctx: ScanContext, node: FlowNode, *, approvals_hold: bool = True) -> bool:
    if not ({OUTBOUND, CODE} & node.roles) or (approvals_hold and approval_gated(ctx, node)):
        return False
    if CODE in node.roles and not ctx.code_allowed:
        return False  # the server refuses to run it
    return not (node.keys & SMART_TRANSFORM) or smart_transform_unrestricted(ctx, node)


def _untrusted_kind(node: FlowNode, *, gated_out: bool) -> str:
    if CALLER_INPUT in node.roles:
        return "caller"
    if TRIGGER in node.roles:
        return "trigger"
    return "outside_owner" if gated_out else "outside"


def _read_kinds(ctx: ScanContext, node: FlowNode) -> list[str]:
    gated_out = owner_only(ctx, node)
    kinds = [_untrusted_kind(node, gated_out=gated_out)] if is_untrusted(ctx, node) else []
    if PRIVATE in node.roles:
        kinds.append("private_owner" if gated_out else "private")
    return kinds


def _reads_forward(graph: FlowGraph, *, gated: bool) -> Callable[[State], list[State]]:
    def forward(state: State) -> list[State]:
        node_id = state[0]
        steps = [(consumer, "tools") for consumer in graph.tool_steps(node_id)]
        if gated and graph.is_gate(node_id):
            return steps
        return steps + [(target, "data") for target in graph.data_targets(node_id)]

    return forward


def _sends_forward(graph: FlowGraph, *, gated: bool) -> Callable[[State], list[State]]:
    def forward(state: State) -> list[State]:
        node_id, slot = state
        steps = [] if slot == "down" else [(consumer, "toolsend") for consumer in graph.tool_steps(node_id)]
        # Policies passes its tools on; what feeds it (its own model) does not reach what they send.
        if (gated and graph.is_gate(node_id)) or graph.is_hub(node_id):
            return steps
        return steps + [(source, "down") for source in graph.data_sources(node_id)]

    return forward


def _reads(ctx: ScanContext, *, gated: bool) -> dict[State, Labels]:
    """What reaches each node; ``gated`` stops at Human Input steps, for text that is run or sent next."""
    key = "reads_gated" if gated else "reads"
    if key not in ctx.cache:
        graph = ctx.graph
        seeds = (((n.id, "own"), kind, n.id) for n in graph.nodes.values() for kind in _read_kinds(ctx, n))
        ctx.cache[key] = spread(seeds, _reads_forward(graph, gated=gated))
    return ctx.cache[key]


def _sends(ctx: ScanContext, *, approvals_hold: bool) -> dict[State, Labels]:
    """Ways out each node reaches; ``approvals_hold`` is off when the one who would approve is the caller."""
    key = "sends" if approvals_hold else "sends_unapproved"
    if key not in ctx.cache:
        graph = ctx.graph
        seeds = (
            ((node.id, "own"), "send_owner" if owner_only(ctx, node) else "send", node.id)
            for node in graph.nodes.values()
            if can_send(ctx, node, approvals_hold=approvals_hold)
        )
        ctx.cache[key] = spread(seeds, _sends_forward(graph, gated=approvals_hold))
    return ctx.cache[key]


def _legs(ctx: ScanContext, model: FlowNode, found: list[list[str]], *, approvals_hold: bool = True) -> Legs:
    """``found`` holds the labels that reached the model: untrusted, private, and ways out."""
    nodes = ctx.graph.nodes
    untrusted, private, outbound = ([nodes[label] for label in labels] for labels in found)
    own_private = [model] if PRIVATE in model.roles else []
    own_send = [model] if can_send(ctx, model, approvals_hold=approvals_hold) else []
    return Legs(tuple(untrusted), tuple(private + own_private), tuple(outbound + own_send))


def model_legs(ctx: ScanContext) -> dict[str, ModelLegs]:
    cached = ctx.cache.get("legs")
    if cached is not None:
        return cached
    hold = not callers_approve(ctx)
    reads, sends = _reads(ctx, gated=False), _sends(ctx, approvals_hold=True)
    visitor_sends = _sends(ctx, approvals_hold=hold)
    legs: dict[str, ModelLegs] = {}
    for model in ctx.graph.with_role(LLM):
        read_states = [(model.id, "data"), (model.id, "tools")]
        send_states = [(model.id, "down"), (model.id, "toolsend")]
        owner = [
            labels_at(reads, read_states, _OWNER_READS),
            labels_at(reads, read_states, _OWNER_PRIVATE),
            labels_at(sends, send_states, _OWNER_SENDS),
        ]
        visitor = [
            labels_at(reads, read_states, _VISITOR_READS),
            labels_at(reads, read_states, ("private",)),
            labels_at(visitor_sends, send_states, ("send",)),
        ]
        legs[model.id] = ModelLegs(
            owner=_legs(ctx, model, owner),
            visitor=_legs(ctx, model, visitor, approvals_hold=hold) if ctx.anonymous else None,
        )
    ctx.cache["legs"] = legs
    return legs


def untrusted_sources(ctx: ScanContext, node_id: str, *, gated: bool = False) -> list[FlowNode]:
    """The node itself when untrusted, then the untrusted sources that reach it, outsiders first.

    A model's output carries what its tools fetched. ``gated`` leaves out what a person approved on the way.
    """
    nodes = ctx.graph.nodes
    if gated and ctx.graph.is_gate(node_id):
        return []  # a person decided what leaves a Human Input step
    states = [(node_id, "data"), (node_id, "tools")] if LLM in nodes[node_id].roles else [(node_id, "data")]
    ids = dict.fromkeys([node_id, *labels_at(_reads(ctx, gated=gated), states, _UNTRUSTED_KINDS)])
    return [nodes[found] for found in ids if is_untrusted(ctx, nodes[found])]


def outsiders_reach(ctx: ScanContext, node_id: str, *, gated: bool = False) -> list[FlowNode]:
    """What callers or outside events send, reaching this node."""
    return [node for node in untrusted_sources(ctx, node_id, gated=gated) if {CALLER_INPUT, TRIGGER} & node.roles]


def outside_reach(ctx: ScanContext, node: FlowNode) -> list[FlowNode]:
    """Caller or event text that reaches the component with no person in between, or an agent that calls it.

    Only text that arrives in runs where the component works counts.
    """
    found = {source.id: source for source in outsiders_reach(ctx, node.id, gated=True)}
    for agent in ctx.graph.tool_consumers(node.id):
        found.update({source.id: source for source in _outsiders_reading(ctx, agent)})
    blocked = owner_only(ctx, node)
    return [source for source in found.values() if not (blocked and CALLER_INPUT in source.roles)]


def _outsiders_reading(ctx: ScanContext, model: FlowNode) -> list[FlowNode]:
    """Caller or event text among what a model reads, in the owner's runs and in runs without a key."""
    legs = model_legs(ctx).get(model.id)
    runs = [run for run in (legs.owner, legs.visitor) if run] if legs else []
    return [source for run in runs for source in run.untrusted if {CALLER_INPUT, TRIGGER} & source.roles]


def open_to_outsiders(ctx: ScanContext, node: FlowNode) -> bool:
    """Someone other than the owner sends text that reaches this component, in runs where it works."""
    return bool(outside_reach(ctx, node))


def after_model(ctx: ScanContext) -> set[str]:
    """Nodes that receive some model's output as data, with no person in between."""
    cached = ctx.cache.get("after_model")
    if cached is None:
        cached = ctx.graph.downstream_of_any(node.id for node in ctx.graph.with_role(LLM))
        ctx.cache["after_model"] = cached
    return cached
