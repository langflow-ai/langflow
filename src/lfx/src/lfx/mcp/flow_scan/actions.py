"""Which agent tools act on the world, and which wait for a person before they do.

A tool "acts" when an agent call can change something on purpose: send a message,
write a record or a file, switch a device, run code, call a write method. A fetch
the agent can only point at a page (the URL tool, an API Request whose fixed method
is GET) reads; so do MCP tools whose names say they read. SQL is reported once, by
its own rule.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from lfx.mcp.flow_scan.component_roles import (
    ACTS,
    CODE,
    FETCH,
    MCP,
    OUTBOUND,
    READ_WORDS,
    WORD,
    WRITE_WORDS,
    verb_of,
)
from lfx.mcp.flow_scan.context import FLOW_CALLERS

if TYPE_CHECKING:
    from lfx.mcp.flow_scan.context import ScanContext
    from lfx.mcp.flow_scan.flow_graph import FlowNode

# Only the Agent component pauses for "Requires approval"; other agent types run gated tools anyway.
APPROVING_AGENT = "agent"
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# Words that make a write verb a noun again: an order's status, release notes, a book search.
_NOUN_AFTER = frozenset(
    {"status", "notes", "search", "history", "details", "info", "list", "lookup", "summary", "count"}
)
_MAX_LABEL = 200
# Verbs that also name a thing before a noun: ``order_status`` and ``release_notes`` describe; ``update_status`` acts.
_NOUN_VERBS = frozenset(
    {"book", "call", "charge", "comment", "commit", "deploy", "import", "merge", "order", "post", "purchase", "push"}
    | {"release", "reply", "run", "schedule", "share", "sign", "transfer", "trigger", "upload"}
)
# Verbs of tools that drive a shell, a browser or a cloud account.
_TOOL_VERBS = frozenset({"apply", "bash", "call", "click", "duplicate", "evaluate", "fill", "fork", "press", "shell"})
_VERBS = READ_WORDS | WRITE_WORDS | _TOOL_VERBS
# Agent code saved before tool approval existed has neither; the server runs saved code by default.
_APPROVAL_CODE = ("ToolApprovalMixin", "_gated_interrupt_on")


def _action_label(node: FlowNode, action: dict[str, Any]) -> str:
    return str(action.get("display_name") or action.get("name") or node.name)[:_MAX_LABEL]


def mcp_writes(action_name: str) -> bool:
    """An MCP tool acts when its name leads with a write verb (``create_issue``, ``kubectl_apply``, ``Bash``).

    A read verb (``get_issue``) reads; a verb that also names a thing, before a noun (``order_status``), and a bare
    ``add`` (a calculator) do not say the tool changes anything.
    """
    words = [word.lower() for word in WORD.findall(action_name)]
    index = next((at for at, word in enumerate(words) if word in _VERBS), None)
    if index is None or words[index] in READ_WORDS:
        return False
    verb, following = words[index], words[index + 1] if index + 1 < len(words) else ""
    if verb in _NOUN_VERBS and following in _NOUN_AFTER:
        return False
    return bool(following) or verb != "add"


def _acting_names(node: FlowNode) -> list[str]:
    """Enabled actions of a tool that act; an MCP action counts only when its name says it writes."""
    return [
        _action_label(node, action)
        for action in node.tool_actions
        if action.get("status") is not False and _action_acts(node, str(action.get("name") or ""))
    ]


def _action_acts(node: FlowNode, name: str) -> bool:
    return mcp_writes(name) if MCP in node.roles else verb_of(name) != "read"


def acts(node: FlowNode) -> bool:
    """The tool can change something on purpose when an agent calls it."""
    if node.keys & FLOW_CALLERS:
        return ACTS in node.roles  # what the flow it runs does; any action when that flow was not read
    if "savetofile" in node.keys:
        return True  # the agent picks the file name, format and content, and where it lands
    if "filesystemtool" in node.keys:
        return node.value("read_only", default=False) is not True
    if not ({OUTBOUND, CODE, ACTS} & node.roles):
        return False
    if "apirequest" in node.keys:
        # The agent fills the URL; the method and any cURL command stay as the owner set them.
        return str(node.value("method", "GET") or "GET").upper() not in READ_METHODS
    if FETCH in node.roles:
        # Fetching or searching reads; what it can leak is the trifecta's concern, not an action to approve.
        return False
    if MCP in node.roles:
        return bool(_acting_names(node))
    return True


def _runs_approval_code(ctx: ScanContext, agent: FlowNode) -> bool:
    code = agent.value("code")
    if not ctx.saved_code_runs or not isinstance(code, str) or not code.strip():
        return True
    return any(marker in code for marker in _APPROVAL_CODE)


def _approves(ctx: ScanContext, agent: FlowNode) -> bool:
    if APPROVING_AGENT not in agent.keys:
        return False
    if any(edge.output == "structured_response" for edge in ctx.graph.outbound(agent.id)):
        return False
    return _runs_approval_code(ctx, agent)


def enforces_approval(ctx: ScanContext, agent: FlowNode) -> bool:
    """Only the Agent component pauses for approval: not while its structured output is used, nor on old code."""
    cache = ctx.cache.setdefault("approves", {})
    if agent.id not in cache:
        cache[agent.id] = _approves(ctx, agent)
    return cache[agent.id]


def unapproved_actions(node: FlowNode, *, approval_enforced: bool = True) -> list[str]:
    """The tool's acting actions that run without a person approving them."""
    if not node.tool_actions:
        return [node.name]
    acting = _acting_names(node)
    if not approval_enforced:
        return acting
    approved = {
        _action_label(node, action)
        for action in node.tool_actions
        if action.get("status") is not False and action.get("approval_actions")
    }
    return [name for name in acting if name not in approved]


def approval_gated(ctx: ScanContext, node: FlowNode) -> bool:
    """Every enabled action waits for a person, and every agent that calls the tool honors that."""
    consumers = ctx.graph.tool_consumers(node.id)
    if not node.tool_actions or not consumers or not all(enforces_approval(ctx, agent) for agent in consumers):
        return False
    return all(action.get("approval_actions") for action in node.tool_actions if action.get("status") is not False)
