"""Fields that run or address the text they receive: code, a query, a request's address, a recipient."""

from __future__ import annotations

from typing import TYPE_CHECKING

from lfx.mcp.flow_scan.component_roles import CODE, FETCH, OUTBOUND, SQL

if TYPE_CHECKING:
    from lfx.mcp.flow_scan.flow_graph import FlowGraph
    from lfx.mcp.flow_scan.flow_nodes import FlowNode

_BY_SEVERITY = ("code", "query", "url", "recipient")
_CODE_FIELDS = {"python_code", "code"}
_QUERY_FIELDS = {"query", "sql_query"}
URL_FIELDS = frozenset({"url_input", "urls", "url", "curl_input"})
_RECIPIENT_FIELDS = {
    "to",
    "cc",
    "bcc",
    "recipient",
    "recipients",
    "recipient_email",
    "email",
    "email_address",
    "channel",
    "channel_id",
    "channel_name",
    "chat_id",
    "phone_number",
    "to_number",
}


def sink_kind(target: FlowNode, field_name: str) -> str:
    """What the field does with its text: ``code``, ``query``, ``url``, ``recipient``, or nothing to report."""
    for kind, fields, role in (("code", _CODE_FIELDS, CODE), ("query", _QUERY_FIELDS, SQL), ("url", URL_FIELDS, FETCH)):
        if field_name in fields and role in target.roles:
            return kind
    if field_name in _RECIPIENT_FIELDS and OUTBOUND in target.roles and FETCH not in target.roles:
        return "recipient"
    # A flow run through Run Flow passes what reaches the node on to its inputs.
    return next((kind for kind in _BY_SEVERITY if kind in target.runs_input), "")


def fixed_fetch(graph: FlowGraph, node: FlowNode) -> bool:
    """A fetch of an address the owner typed into the flow, not one a caller, a model or an agent picks."""
    if FETCH not in node.roles or graph.used_as_tool(node.id):
        return False
    return not any(edge.field_name in URL_FIELDS for edge in graph.inbound(node.id))
