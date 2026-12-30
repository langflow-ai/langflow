"""Rules about what models and agents read, see and can send: the shape of the graph.

The central one is the "lethal trifecta": a model that reads content an attacker
can write, sees private data, and can send something out. Prompt injection has no
reliable fix, so a flow is safe only when no model holds all three at once.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from lfx.mcp.flow_scan.actions import acts, enforces_approval, unapproved_actions
from lfx.mcp.flow_scan.component_roles import AGENT, CALLER_INPUT, CODE, FILES, LLM, TRIGGER, VECTOR
from lfx.mcp.flow_scan.findings import Finding, name_list
from lfx.mcp.flow_scan.legs import callers_approve, model_legs, owner_only, untrusted_sources
from lfx.mcp.flow_scan.reach import full
from lfx.mcp.flow_scan.sinks import fixed_fetch

if TYPE_CHECKING:
    from lfx.mcp.flow_scan.context import ScanContext
    from lfx.mcp.flow_scan.flow_graph import FlowNode
    from lfx.mcp.flow_scan.legs import Legs, ModelLegs

_INSTRUCTION_FIELDS = {"system_prompt", "system_message", "instructions", "format_instructions"}
_INGEST_FIELDS = {"ingest_data", "input_df", "documents"}
_ITERATION_LIMIT = 30
_UNLIMITED = 1_000_000
_TOOL_LIMIT = 20


def _names(nodes: list[FlowNode] | tuple[FlowNode, ...]) -> str:
    return name_list(node.name for node in nodes)


def _trifecta(found: ModelLegs) -> tuple[Legs, str] | None:
    """The run that has all three legs, and how bad it is: critical when outsiders steer it themselves."""
    if found.visitor is not None and found.visitor.complete:
        return found.visitor, "critical"
    if found.owner.complete:
        steered = any(TRIGGER in node.roles for node in found.owner.untrusted)
        return found.owner, "critical" if steered else "high"
    return None


def lethal_trifecta(ctx: ScanContext) -> list[Finding]:
    """One finding per pair of what is read and what is seen; models and ways out that share it are merged."""
    groups: dict[tuple[str, frozenset[str], frozenset[str]], dict[str, dict[str, FlowNode]]] = {}
    for model in ctx.graph.with_role(LLM):
        hit = _trifecta(model_legs(ctx)[model.id])
        if hit is None:
            continue
        legs, severity = hit
        key = (severity, frozenset(n.id for n in legs.untrusted), frozenset(n.id for n in legs.private))
        group = groups.setdefault(key, {"models": {}, "untrusted": {}, "private": {}, "outbound": {}})
        group["models"][model.id] = model
        for part, nodes in (("untrusted", legs.untrusted), ("private", legs.private), ("outbound", legs.outbound)):
            group[part].update({node.id: node for node in nodes})
    return [_trifecta_finding(severity, group) for (severity, _, _), group in groups.items()]


def _trifecta_finding(severity: str, group: dict[str, dict[str, FlowNode]]) -> Finding:
    models, untrusted = list(group["models"].values()), list(group["untrusted"].values())
    private, outbound = list(group["private"].values()), list(group["outbound"].values())
    involved = {node.id: node for node in [*models, *untrusted, *private, *outbound]}
    return Finding(
        rule="lethal-trifecta",
        severity=severity,
        title="One model reads untrusted content, sees private data and can send data out",
        components=[node.ref() for node in involved.values()],
        evidence=(
            f"{_names(models)} reads {_names(untrusted)}; sees {_names(private)}; can send through {_names(outbound)}"
        ),
        risk=(
            "Text an attacker controls (a web page, a document, a message) can instruct the model to send the "
            "private data out through the outbound path. No prompt wording or classifier reliably stops this."
        ),
        fix=(
            "Break one leg: let one agent read untrusted content without private data or outbound tools and pass "
            "only a summary on; fix the outbound URL or recipients; or require approval on the outbound action, or "
            "put a Human Input step before it. If the answer is shown in a UI that renders markdown images, that "
            "is an outbound path too."
        ),
        refs=("LLM01", "LLM02", "LLM06", "ASI01", "ASI02", "AML.T0051.001", "AML.T0086"),
    )


def _injected(ctx: ScanContext, found: ModelLegs | None, tools: list[FlowNode]) -> list[FlowNode]:
    """Untrusted content that reaches an agent in a run where its acting tools work, the tools' own output aside."""
    if found is None:
        return []
    sources = list(found.owner.untrusted)
    if found.visitor is not None and any(not owner_only(ctx, tool) for tool in tools):
        sources += found.visitor.untrusted
    acting = {tool.id for tool in tools}
    # Past the cap, the sources kept may all be acting tools while others went uncounted.
    return sources if full(sources) else [node for node in sources if node.id not in acting]


def _unapproved_tools(ctx: ScanContext, agent: FlowNode, *, approving: bool) -> tuple[list[FlowNode], list[str]]:
    """The agent's tools that act with no person approving, and those actions; code the server refuses never runs."""
    tools: list[FlowNode] = []
    unapproved: list[str] = []
    for tool in ctx.graph.tools_of(agent.id):
        runs = acts(tool) and (ctx.code_allowed or CODE not in tool.roles)
        # An A2A caller answers the approval of any tool it can use.
        enforced = approving and not (callers_approve(ctx) and not owner_only(ctx, tool))
        names = unapproved_actions(tool, approval_enforced=enforced) if runs else []
        if names:
            unapproved.extend(names)
            tools.append(tool)
    return tools, unapproved


_A2A_FIX = " A2A callers answer approvals themselves: set the project's authentication so they need a key."


def _approval_note(agent: FlowNode, *, approving: bool, answered: bool) -> str:
    if not approving:
        return f" ({agent.name} does not pause for approval here)"
    return " (A2A callers answer any approval themselves)" if answered else ""


def actions_without_approval(ctx: ScanContext) -> list[Finding]:
    findings = []
    legs = model_legs(ctx)
    for agent in ctx.graph.with_role(AGENT):
        approving = enforces_approval(ctx, agent)
        tools, unapproved = _unapproved_tools(ctx, agent, approving=approving)
        if not unapproved:
            continue
        answered = approving and callers_approve(ctx)
        note = _approval_note(agent, approving=approving, answered=answered)
        findings.append(
            Finding(
                rule="actions-without-approval",
                severity="high" if _injected(ctx, legs.get(agent.id), tools) else "medium",
                title="The agent can take actions without a person approving them",
                components=[agent.ref(), *[tool.ref() for tool in tools]],
                evidence=f"no approval on: {name_list(unapproved[:40])}{note}",
                risk=(
                    "A misread instruction or a prompt injection makes the agent send, change or delete things on "
                    "its own; there is no undo for a sent message or a deleted record."
                ),
                fix=(
                    "Open each tool's Actions table, turn on Requires approval for actions that send, change or "
                    "delete, and turn off actions the flow does not need. Only the Agent component pauses for "
                    "approval, with its current code and not while its structured output is in use: otherwise "
                    "update the component or add a Human Input step. Check that approvals reach whoever runs the "
                    "flow (Playground, API or MCP) before relying on them."
                )
                + (_A2A_FIX if answered else ""),
                refs=("LLM06", "ASI02", "ASI09", "AML.T0053", "AML.T0101"),
            )
        )
    return findings


def _instruction_severity(ctx: ScanContext, model: FlowNode, sources: list[FlowNode]) -> str:
    """Owner documents, or a visitor's own text in a model that sees nothing private, are weaker channels."""
    if not full(sources) and all(FILES in node.roles for node in sources):
        return "low"
    visitor = model_legs(ctx)[model.id].visitor
    nothing_to_leak = visitor is not None and not visitor.private
    return "low" if nothing_to_leak and all(CALLER_INPUT in node.roles for node in sources) else "medium"


def _instruction_sources(ctx: ScanContext, model: FlowNode) -> dict[str, tuple[list[FlowNode], str]]:
    """For each instruction field: the untrusted sources, and the components they come through when not direct."""
    by_field: dict[str, tuple[dict[str, FlowNode], dict[str, FlowNode]]] = {}
    for edge in ctx.graph.inbound(model.id):
        sources = untrusted_sources(ctx, edge.source) if edge.field_name in _INSTRUCTION_FIELDS else []
        if sources:
            found, through = by_field.setdefault(edge.field_name, ({}, {}))
            found.update({node.id: node for node in sources})
            if edge.source not in found:
                through[edge.source] = ctx.graph.nodes[edge.source]
    return {
        field_name: (list(found.values()), f" (through {_names(list(through.values()))})" if through else "")
        for field_name, (found, through) in by_field.items()
    }


def untrusted_into_instructions(ctx: ScanContext) -> list[Finding]:
    findings = []
    for model in ctx.graph.with_role(LLM):
        for field_name, (sources, via) in _instruction_sources(ctx, model).items():
            findings.append(
                Finding(
                    rule="untrusted-text-in-instructions",
                    severity=_instruction_severity(ctx, model, sources),
                    title="Outside text is placed in the model's instructions",
                    components=[model.ref(), *[node.ref() for node in sources]],
                    field_name=field_name,
                    evidence=f"{_names(sources)}{via} → {model.name} ({field_name})",
                    risk=(
                        "The model gives its instructions the most weight, so text placed there can override the "
                        "rules you wrote and leak them."
                    ),
                    fix=(
                        "Keep the system prompt fixed. Pass outside content in the user message, inside clear "
                        "delimiters, and tell the model to treat it as data."
                    ),
                    refs=("LLM01", "LLM07", "ASI01", "AML.T0051", "AML.T0080"),
                )
            )
    return findings


def _ingested(ctx: ScanContext, store: FlowNode) -> list[FlowNode]:
    """Untrusted content written into the store; uploads are the owner's own documents.

    Runs without a key cannot reach a store that needs the owner's credentials, so their text does not count there.
    """
    visitors_blocked = owner_only(ctx, store)
    found: dict[str, FlowNode] = {}
    for edge in ctx.graph.inbound(store.id):
        if edge.field_name in _INGEST_FIELDS:
            for node in untrusted_sources(ctx, edge.source):
                if FILES not in node.roles and not (visitors_blocked and CALLER_INPUT in node.roles):
                    found[node.id] = node
    return list(found.values())


def untrusted_into_knowledge(ctx: ScanContext) -> list[Finding]:
    findings = []
    for store in ctx.graph.with_role(VECTOR):
        sources = _ingested(ctx, store)
        if not sources:
            continue
        owner_pages = not full(sources) and all(fixed_fetch(ctx.graph, node) for node in sources)
        findings.append(
            Finding(
                rule="untrusted-content-indexed",
                severity="info" if owner_pages else "medium",
                title="Content from outside is written into a knowledge base",
                components=[store.ref(), *[node.ref() for node in sources]],
                evidence=f"{_names(sources)} → {store.name}",
                risk=(
                    "A handful of planted documents is enough to steer what the model answers or does for everyone "
                    "who later searches this base (RAG poisoning)."
                ),
                fix=(
                    "Index only reviewed sources, record where each document came from, and keep content from users "
                    "or the web in a separate collection from trusted documents."
                ),
                refs=("LLM04", "LLM08", "ASI06", "AML.T0070"),
            )
        )
    return findings


def _iteration_problem(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return ""
    if (isinstance(value, float) and math.isnan(value)) or value <= _ITERATION_LIMIT:
        return ""
    return "max_iterations unlimited" if value >= _UNLIMITED else f"max_iterations {int(value)}"


def agent_limits(ctx: ScanContext) -> list[Finding]:
    findings = []
    for agent in ctx.graph.with_role(AGENT):
        tool_count = len(ctx.graph.tools_of(agent.id))
        problems = [_iteration_problem(agent.value("max_iterations"))]
        problems.append(f"{tool_count} tools" if tool_count > _TOOL_LIMIT else "")
        if not any(problems):
            continue
        findings.append(
            Finding(
                rule="agent-limits",
                severity="low",
                title="The agent has a large budget or many tools",
                components=[agent.ref()],
                evidence=", ".join(problem for problem in problems if problem),
                risk=(
                    "Each step is a paid model call, and a loop or an injection can burn the budget; every extra "
                    "tool is something an injection can call."
                ),
                fix="Keep max_iterations near the default (15) and give the agent only the tools this task needs.",
                refs=("LLM06", "LLM10", "ASI02", "AML.T0034.002"),
            )
        )
    return findings


RULES = (
    lethal_trifecta,
    actions_without_approval,
    untrusted_into_instructions,
    untrusted_into_knowledge,
    agent_limits,
)
