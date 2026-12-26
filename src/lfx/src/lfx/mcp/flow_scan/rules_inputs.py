"""Rules about text that ends up as code, a database query, a request address or a message's recipient.

Model output is untrusted, and so is what a caller, an outside event or a fetched
page sends. When either reaches a field that is run or followed, whoever steered it
gets code execution, SQL injection, a request to the address they choose, or a
message sent wherever they say. Code fed from outside is reported by the code rule.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from lfx.mcp.flow_scan.actions import READ_METHODS
from lfx.mcp.flow_scan.component_roles import CALLER_INPUT, CODE, LLM, PRIVATE
from lfx.mcp.flow_scan.findings import Finding, name_list
from lfx.mcp.flow_scan.legs import after_model, model_legs, outsiders_reach, owner_only, untrusted_sources
from lfx.mcp.flow_scan.sinks import sink_kind

if TYPE_CHECKING:
    from collections.abc import Iterator

    from lfx.mcp.flow_scan.context import ScanContext
    from lfx.mcp.flow_scan.flow_graph import FlowEdge, FlowNode


def _fields(ctx: ScanContext) -> Iterator[tuple[FlowNode, str, str, list[FlowEdge]]]:
    """``(target, field, kind, edges)`` for every field that runs or addresses what reaches it."""
    for target in ctx.graph.nodes.values():
        by_field: dict[str, list[FlowEdge]] = {}
        for edge in ctx.graph.inbound(target.id):
            if sink_kind(target, edge.field_name):
                by_field.setdefault(edge.field_name, []).append(edge)
        for field_name, edges in by_field.items():
            yield target, field_name, sink_kind(target, field_name), edges


def _sees_private(ctx: ScanContext) -> set[str]:
    """Nodes downstream of a model that sees private data, those models included."""
    cached = ctx.cache.get("sees_private")
    if cached is None:
        seeing = [model_id for model_id, legs in model_legs(ctx).items() if legs.owner.private]
        cached = set(seeing) | ctx.graph.downstream_of_any(seeing)
        ctx.cache["sees_private"] = cached
    return cached


def _model_sources(ctx: ScanContext, kind: str, target: FlowNode, edges: list[FlowEdge]) -> list[FlowNode]:
    """Models, or what follows one, that write this field; an address counts only with something to leak in it."""
    downstream = after_model(ctx)
    sources = [ctx.graph.nodes[edge.source] for edge in edges]
    models = list({n.id: n for n in sources if LLM in n.roles or n.id in downstream}.values())
    if kind == "recipient" or not models or not _worth_reporting(ctx, kind, target, models):
        return []
    return models


def _worth_reporting(ctx: ScanContext, kind: str, target: FlowNode, models: list[FlowNode]) -> bool:
    """Code and queries always matter; an address the model picks, only with something private to send.

    The request itself can be the private part: it carries the owner's credentials to whatever address it gets.
    """
    if kind != "url" or PRIVATE in target.roles:
        return True
    return bool(_sees_private(ctx) & {node.id for node in models})


def _steered(ctx: ScanContext, target: FlowNode, models: list[FlowNode]) -> bool:
    """Text callers or outside events send reaches the models, in runs where the target works."""
    blocked = owner_only(ctx, target)
    reached = (node for model in models for node in outsiders_reach(ctx, model.id))
    return any(not (blocked and CALLER_INPUT in node.roles) for node in reached)


def model_output_into_code(ctx: ScanContext) -> list[Finding]:
    findings = []
    for target, field_name, kind, edges in _fields(ctx):
        models = _model_sources(ctx, kind, target, edges)
        if not models:
            continue
        steered = _steered(ctx, target, models)
        findings.append(
            Finding(
                rule="model-output-runs",
                severity="critical" if steered else "high",
                title="Model output is used as code, a query or a URL",
                components=[*[node.ref() for node in models], target.ref()],
                field_name=field_name,
                evidence=f"{name_list(node.name for node in models)} → {target.name} ({field_name})",
                risk=(
                    "Model output is untrusted input: whatever steered the model can turn this into code "
                    "execution, SQL injection or a request that carries data to an address it picks."
                ),
                fix=(
                    "Do not pass model text straight into code, SQL or URLs. Let the model pick from fixed "
                    "options, validate the value against an allow-list, or use parameterized queries."
                ),
                refs=("LLM05", "ASI05", "AML.T0050", "AML.T0102", "CWE-94"),
            )
        )
    return findings


def _outside_sources(ctx: ScanContext, target: FlowNode, edges: list[FlowEdge]) -> list[FlowNode]:
    downstream, blocked = after_model(ctx), owner_only(ctx, target)
    found: dict[str, FlowNode] = {}
    for edge in edges:
        source = ctx.graph.nodes[edge.source]
        if LLM in source.roles or source.id in downstream:
            continue
        for node in untrusted_sources(ctx, source.id, gated=True):
            if not (blocked and CALLER_INPUT in node.roles):
                found[node.id] = node
    return list(found.values())


def _outside_severity(kind: str, target: FlowNode) -> str:
    """A query runs, and a recipient gets mail sent as you.

    An address matters when the request carries your credentials or writes; otherwise it only fetches a page.
    """
    if kind in {"query", "code"}:
        return "critical"
    if kind == "recipient":
        return "medium"
    writes = str(target.value("method", "GET") or "GET").upper() not in READ_METHODS
    return "high" if PRIVATE in target.roles or ("apirequest" in target.keys and writes) else "low"


def outside_input_runs(ctx: ScanContext) -> list[Finding]:
    """Caller, event or fetched text that reaches code, a query, a request address or a recipient without a model."""
    findings = []
    for target, field_name, kind, edges in _fields(ctx):
        # Code components have their own rule; a flow run through Run Flow can run its input as code.
        sources = [] if kind == "code" and CODE in target.roles else _outside_sources(ctx, target, edges)
        if not sources:
            continue
        findings.append(
            Finding(
                rule="outside-input-runs",
                severity=_outside_severity(kind, target),
                title="Text from outside the flow is run, or used as a query, a URL or a recipient",
                components=[*[node.ref() for node in sources], target.ref()],
                field_name=field_name,
                evidence=f"{name_list(node.name for node in sources)} → {target.name} ({field_name})",
                risk=(
                    "Whoever writes that text decides the query the database executes, the address the request "
                    "goes to along with any credentials it carries, or who receives a message sent as you."
                ),
                fix=(
                    "Never pass outside text straight into these fields. Fix the address and the recipients in the "
                    "component, use parameterized queries, and map inputs to a short list of allowed values."
                ),
                refs=("LLM05", "ASI05", "AML.T0049", "CWE-89", "CWE-918"),
            )
        )
    return findings


RULES = (model_output_into_code, outside_input_runs)
