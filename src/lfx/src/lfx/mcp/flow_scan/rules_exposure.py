"""Rules about who can reach the flow, and about the Langflow server it runs on."""

from __future__ import annotations

from typing import TYPE_CHECKING

from lfx.mcp.flow_scan.component_roles import (
    ACTS,
    AGENT,
    CODE,
    FETCH,
    FILES,
    GUARD,
    HITL,
    LLM,
    MCP,
    MEMORY,
    OUTBOUND,
    PRIVATE,
    SQL,
    TRIGGER,
    VECTOR,
)
from lfx.mcp.flow_scan.findings import Finding, name_list
from lfx.mcp.flow_scan.flow_graph import TOOLS_FIELD
from lfx.mcp.flow_scan.legs import model_legs, outside_reach, owner_only, untrusted_sources

if TYPE_CHECKING:
    from lfx.mcp.flow_scan.context import ScanContext
    from lfx.mcp.flow_scan.flow_graph import FlowNode

# Every critical unauthenticated RCE and webhook bypass published so far is fixed by 1.10.3.
_CRITICAL_FLOOR = "1.10.3"
# Admin-only custom code and mandatory webhook keys by default (MCP API-key auth by default came in 1.13.2).
_SECURE_DEFAULTS = "1.13.3"
# A memory component also scopes by user_id (Mem0); any component can pin session_id.
_MEMORY_SCOPE_FIELDS = ("session_id", "user_id")
# Webhook runs default the session to the flow ID. The public playground, MCP calls, A2A contexts and
# event triggers each get their own session unless a component pins one.
_SHARED_BY_DEFAULT = "webhook"
# Langflow keeps chat history only for messages that pass through these; external memories keep their own.
_MESSAGE_STORES = frozenset({"chatinput", "chatoutput"})
_RISKY_TOOL_ROLES = frozenset({OUTBOUND, CODE, ACTS, PRIVATE, SQL, FETCH, MCP})
# Callers who get the flow's answer back; webhook and trigger callers only get an acknowledgement.
_ANSWERED = ("public link", "MCP tool", "A2A agent")
# Langflow's own history is kept per public-link visitor; these memories keep theirs by session or user only.
_OWN_HISTORY = frozenset({"memory", "memorybase"})


def _usable_by_visitors(ctx: ScanContext, node: FlowNode) -> bool:
    return not owner_only(ctx, node)


def _risky_for_visitors(ctx: ScanContext) -> list[FlowNode]:
    """Tools that act or reach data, and private data, that runs without a key can still use."""
    graph = ctx.graph
    tools = {edge.source: graph.nodes[edge.source] for edge in graph.edges if edge.field_name == TOOLS_FIELD}
    risky = [tool for tool in tools.values() if tool.roles & _RISKY_TOOL_ROLES]
    risky += [node for node in graph.with_role(PRIVATE) if node.id not in tools]
    return [node for node in risky if _usable_by_visitors(ctx, node)]


def public_flow_runs_models(ctx: ScanContext) -> list[Finding]:
    if "public link" not in ctx.reachable or not ctx.graph.with_role(LLM):
        return []
    # A chat-only demo is rate limited per visitor; tools that act or reach data, or private data, make it risky.
    usable = _risky_for_visitors(ctx)
    return [
        Finding(
            rule="public-flow",
            severity="medium" if usable else "low",
            title="Anyone with the link can run this flow and its models",
            components=[node.ref() for node in usable],
            evidence="the flow is shared as a public playground"
            + (f"; visitors can use {name_list(node.name for node in usable)}" if usable else ""),
            risk=(
                "Strangers can send any input, including prompt injections, and every message is a paid model call "
                "on your keys (denial of wallet)."
            ),
            fix=(
                "Make the flow private unless it must be public. If it stays public, keep "
                "LANGFLOW_PUBLIC_FLOW_RATE_LIMIT_PER_MINUTE low, set spending limits at the model provider, and give "
                "the flow no private data and no tools that act."
            ),
            refs=("LLM10", "LLM01", "AML.T0034", "AML.T0049"),
        )
    ]


def webhook_without_key(ctx: ScanContext) -> list[Finding]:
    if "webhook" not in ctx.reachable or ctx.config.get("webhook_auth_enable") is not False:
        return []
    if ctx.version_below(_SECURE_DEFAULTS) is False:
        return []
    return [
        Finding(
            rule="webhook-without-key",
            severity="high",
            title="The webhook runs the flow without an API key",
            evidence="webhook authentication is off on this server",
            risk="Anyone who learns the URL can run the flow, inject text into it and spend your model budget.",
            fix=(
                "Upgrade to 1.13.3 or later, where webhooks always need the owner's API key, or put a gateway "
                "that checks the sender in front of the webhook URL."
            ),
            refs=("LLM10", "LLM01", "AML.T0049", "CWE-306"),
        )
    ]


def _reads_history(ctx: ScanContext) -> list[FlowNode]:
    """Components that recall earlier messages; Langflow's own history is empty when no message is ever kept."""
    kept = any(node.keys & _MESSAGE_STORES for node in ctx.graph.nodes.values())
    readers = [node for node in ctx.graph.with_role(MEMORY) if kept or node.key != "memory"]
    for agent in ctx.graph.with_role(AGENT):
        history = agent.value("n_messages")
        if kept and isinstance(history, (int, float)) and not isinstance(history, bool) and history > 0:
            readers.append(agent)
    return readers


def _fixed_session(ctx: ScanContext, node: FlowNode) -> bool:
    """The component pins every run to one session (or, in a memory, one user) typed into the flow."""
    names = _MEMORY_SCOPE_FIELDS if MEMORY in node.roles else _MEMORY_SCOPE_FIELDS[:1]
    for name in names:
        value = node.value(name)
        if isinstance(value, str) and value.strip() and not ctx.graph.inbound(node.id, name):
            return True
    return False


def _recalls_everyone(node: FlowNode) -> bool:
    """A Memory Base set to search all conversations, not only the caller's session."""
    return "memorybase" in node.keys and node.value("filter_by_session", default=True) is False


def _pins_for_everyone(ctx: ScanContext, node: FlowNode) -> bool:
    """A pinned session mixes callers, except public-link visitors in Langflow's own history.

    A trigger can also share one session across all its deliveries.
    """
    if TRIGGER in node.roles and node.value("share_session") is True:
        return True
    if not _fixed_session(ctx, node):
        return False
    shared_callers = [kind for kind in ctx.reachable if kind != "public link"]
    return bool(shared_callers) or (MEMORY in node.roles and node.key not in _OWN_HISTORY)


def _feeds_outsiders(ctx: ScanContext, node: FlowNode) -> bool:
    """Outside text reaches the component, or the model it hands its memory to."""
    targets = [ctx.graph.nodes[target] for target in ctx.graph.data_targets(node.id) if target in ctx.graph.nodes]
    sources = [source for found in [node, *targets] for source in outside_reach(ctx, found)]
    # Visitors cannot reach a store that needs the owner; webhook and trigger runs hold the owner's key.
    return any(TRIGGER in source.roles or not owner_only(ctx, node) for source in sources)


def _pinned(ctx: ScanContext) -> list[FlowNode]:
    return [node for node in ctx.graph.nodes.values() if _pins_for_everyone(ctx, node) and _feeds_outsiders(ctx, node)]


def _answers_reach_callers(ctx: ScanContext) -> bool:
    """Callers see what the model says: they get the answer, or a model can send it out."""
    if any(kind in _ANSWERED for kind in ctx.reachable):
        return True
    return any(legs.owner.outbound for legs in model_legs(ctx).values())


def _shared_memory(ctx: ScanContext, readers: list[FlowNode], fixed: list[FlowNode]) -> tuple[str, str] | None:
    """How callers end up sharing history, and how bad it is."""
    everyone = [node for node in readers if _recalls_everyone(node)]
    if everyone:
        return f"{name_list(node.name for node in everyone)} searches every session", "high"
    if fixed:
        return f"session ID fixed to one value in {name_list(node.name for node in fixed)}", "high"
    if _SHARED_BY_DEFAULT in ctx.reachable:
        return "webhook runs share one session, the flow ID", "medium"
    return None


def shared_conversation_memory(ctx: ScanContext) -> list[Finding]:
    readers = [node for node in _reads_history(ctx) if _feeds_outsiders(ctx, node)]
    fixed = _pinned(ctx)
    visible = readers and _answers_reach_callers(ctx)
    shared = _shared_memory(ctx, readers, fixed) if visible else None
    if shared is None:
        return []
    evidence, severity = shared
    return [
        Finding(
            rule="shared-conversation-memory",
            severity=severity,
            title="Callers can read each other's conversations",
            components=[node.ref() for node in {n.id: n for n in [*readers, *fixed]}.values()],
            field_name="session_id",
            evidence=evidence,
            risk=(
                "Chat history is grouped by session ID. When callers share one, the model can repeat one person's "
                "messages to another."
            ),
            fix=(
                "Leave session_id empty in the components, keep Memory Base filtered by session, and have the "
                "calling app send a unique, unguessable session_id per end user (never an email or a counter)."
            ),
            refs=("LLM02", "ASI06", "AML.T0092", "AML.T0085.002"),
        )
    ]


def _answering_visitors(ctx: ScanContext) -> tuple[list[FlowNode], dict[str, FlowNode]]:
    """Models that see private data in runs without a key, with no way out but the answer; and that data."""
    legs = model_legs(ctx)
    exposed_private: dict[str, FlowNode] = {}
    models: list[FlowNode] = []
    for model in ctx.graph.with_role(LLM):
        found = legs[model.id].visitor
        if found is not None and found.private and not found.complete:
            models.append(model)
            exposed_private.update({node.id: node for node in found.private if node.id != model.id})
    return models, exposed_private


def private_data_to_visitors(ctx: ScanContext) -> list[Finding]:
    """Anyone without a key can ask an exposed model for the private data it reads; the chat is the way out."""
    if not ctx.anonymous:
        return []
    models, exposed_private = _answering_visitors(ctx)
    if not exposed_private:
        return []
    # Documents and indexes may be meant for every visitor; mail, records and databases rarely are.
    library_only = all({VECTOR, FILES} & node.roles for node in exposed_private.values())
    return [
        Finding(
            rule="private-data-to-visitors",
            severity="medium" if library_only else "high",
            title="People without a key can ask the model for private data",
            components=[node.ref() for node in [*models, *exposed_private.values()]],
            evidence=f"{name_list(node.name for node in exposed_private.values())} answers anyone reaching the flow",
            risk=(
                "The model shares what it reads with whoever asks. Strangers can request the data directly or "
                "talk the model past its instructions."
            ),
            fix=(
                "Give an anonymous flow only data every visitor may see, scope retrieval to the person asking, or "
                "require an API key (keep the flow private, set the project's MCP authentication)."
            ),
            refs=("LLM02", "LLM06", "ASI03", "AML.T0049", "AML.T0086"),
        )
    ]


def _guards_input(ctx: ScanContext) -> bool:
    """A guardrail that outside text reaches before some model does; one on the answer alone does not count."""
    screening = [guard.id for guard in ctx.graph.with_role(GUARD) if untrusted_sources(ctx, guard.id)]
    models = {node.id for node in ctx.graph.with_role(LLM)}
    return bool(screening) and bool(ctx.graph.downstream_of_any(screening) & models)


def no_guardrail_on_exposed_flow(ctx: ScanContext) -> list[Finding]:
    if not ctx.exposed or not ctx.graph.with_role(LLM) or ctx.graph.with_role(HITL) or _guards_input(ctx):
        return []
    return [
        Finding(
            rule="no-guardrail",
            severity="low",
            title="Outside input reaches the model with no check in between",
            evidence=f"exposed through {', '.join(ctx.reachable)}; no Guardrails component checks the input",
            risk=(
                "Nothing screens prompt injections, jailbreaks or personal data before the model, or the "
                "answer before it leaves."
            ),
            fix=(
                "Add a Guardrails component on the input (and on the output for customer-facing flows). Treat it "
                "as one layer: classifiers miss attacks, so keep tools and data access minimal as well."
            ),
            refs=("LLM01", "LLM05", "ASI01", "AML.T0051"),
        )
    ]


def outdated_server(ctx: ScanContext) -> list[Finding]:
    if ctx.version_below(_CRITICAL_FLOOR):
        return [
            Finding(
                rule="outdated-langflow",
                severity="critical",
                title=f"Langflow {ctx.version} has known critical vulnerabilities",
                evidence=f"server version {ctx.version}, below {_CRITICAL_FLOOR}",
                risk=(
                    "Published flaws in older versions let unauthenticated attackers run code on the server "
                    "(for example CVE-2025-3248) and run flows through webhooks or MCP server settings."
                ),
                fix=f"Upgrade Langflow to the latest release, {_SECURE_DEFAULTS} at the very least.",
                refs=("LLM03", "ASI04", "AML.T0049", "CWE-1104"),
            )
        ]
    if ctx.version_below(_SECURE_DEFAULTS):
        return [
            Finding(
                rule="outdated-langflow",
                severity="high",
                title=f"Langflow {ctx.version} predates the secure defaults",
                evidence=f"server version {ctx.version}, below {_SECURE_DEFAULTS}",
                risk=(
                    "Before 1.13.3 any user could run custom code and webhooks could run without a key; before "
                    "1.13.2 new MCP projects had no authentication."
                ),
                fix="Upgrade Langflow to the latest release.",
                refs=("LLM03", "ASI04", "CWE-1104"),
            )
        ]
    return []


def custom_code_open_to_everyone(ctx: ScanContext) -> list[Finding]:
    config = ctx.config
    if config.get("allow_custom_components") is not True or config.get("custom_component_admin_only") is not False:
        return []
    return [
        Finding(
            rule="custom-code-open",
            severity="medium",
            title="Every user of this server can run their own Python code",
            evidence="custom components are allowed and not limited to admins",
            risk="Custom component code runs with the server's rights, so any account can reach other users' data.",
            fix="Set LANGFLOW_CUSTOM_COMPONENT_ADMIN_ONLY=true (the default since 1.13.3).",
            refs=("ASI05", "ASI03", "AML.T0050"),
        )
    ]


RULES = (
    public_flow_runs_models,
    private_data_to_visitors,
    webhook_without_key,
    shared_conversation_memory,
    no_guardrail_on_exposed_flow,
    outdated_server,
    custom_code_open_to_everyone,
)
