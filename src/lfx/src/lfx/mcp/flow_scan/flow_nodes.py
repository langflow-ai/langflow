"""Components of a saved flow as the scan sees them: what each one is and what it can do."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from lfx.mcp.flow_scan.component_roles import (
    ACTS,
    CODE,
    FETCH,
    MCP,
    OUTBOUND,
    PAGE_FETCHERS,
    PRIVATE,
    SQL,
    UNTRUSTED,
    VECTOR,
    WEB_READERS,
    normalize_component_name,
    roles_for,
    verb_of,
    writes,
)
from lfx.mcp.flow_scan.credentials import sends_credentials, setting
from lfx.mcp.flow_scan.detectors import header_pairs, url_credentials
from lfx.utils.secrets import is_secret_name

_NOTE_TYPES = {"note", "notenode"}


MAX_GROUP_DEPTH = 5


_MODEL_FIELDS = ("llm", "agent_llm")


_FETCHERS_WITH_HEADERS = frozenset({"apirequest", "url"})


# A data store whose operation the agent picks can write; a transform's operations only reshape data.
_DATA_STORES = frozenset({PRIVATE, VECTOR, SQL})


_MAX_NAME = 1_000


_OPERATION_FIELD = re.compile(r"operation|action|command|method")


@dataclass(frozen=True)
class FlowNode:
    id: str
    name: str
    type_name: str
    class_name: str
    template: dict[str, Any]
    edited: bool
    roles: frozenset[str]
    tool_actions: tuple[dict[str, Any], ...]
    # The normalized class name and node type; either can identify the component.
    keys: frozenset[str] = frozenset()
    key: str = ""
    is_group: bool = False
    # The component was switched to tool mode on the canvas: an agent fills its tool inputs.
    tool_mode: bool = False
    # A stand-in the scan adds (a Loop's finished list) points findings at the component it stands for.
    ref_id: str = ""
    # What a flow run through Run Flow does with its input before any model reads it: code, query, url, recipient.
    runs_input: frozenset[str] = frozenset()

    def ref(self) -> dict[str, str]:
        return {"id": self.ref_id or self.id, "name": self.name}

    def field(self, name: str) -> dict[str, Any] | None:
        value = self.template.get(name)
        return value if isinstance(value, dict) else None

    def value(self, name: str, default: Any = None) -> Any:
        found = self.field(name)
        return found.get("value", default) if found else default


def as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _node_id(raw: dict[str, Any]) -> str:
    value = raw.get("id")
    return str(value) if isinstance(value, (str, int)) and str(value) else ""


def _has_language_model(inner: dict[str, Any], template: dict[str, Any]) -> bool:
    """A language model picker or handle, or an output that hands a model on; embedding models do not count."""
    picker = any(
        isinstance(spec, dict) and spec.get("_input_type") == "ModelInput" and spec.get("model_type") != "embedding"
        for spec in template.values()
    )
    handle = any(isinstance(template.get(name), dict) for name in _MODEL_FIELDS)
    outputs = as_list(inner.get("outputs"))
    return picker or handle or any("LanguageModel" in as_list(as_dict(output).get("types")) for output in outputs)


def _action_names(template: dict[str, Any]) -> list[str]:
    """The enabled actions of a tool-mode node, and the action a service component is set to run."""
    names = [
        str(row.get("name") or "")
        for row in as_list(as_dict(template.get("tools_metadata")).get("value"))
        if isinstance(row, dict) and row.get("status") is not False
    ]
    picked = as_list(as_dict(template.get("action_button")).get("value"))
    names.extend(str(item.get("name") or "") if isinstance(item, dict) else str(item) for item in picked)
    return names


def _writes_by_choice(template: dict[str, Any]) -> bool:
    """An operation the agent picks that offers writing (Insert, Update, Delete).

    Other choices, such as a sort order, only shape what is read.
    """
    return any(
        _OPERATION_FIELD.search(name) and spec.get("tool_mode") is True and any(writes(str(o)) for o in options)
        for name, spec in template.items()
        if isinstance(spec, dict)
        for options in [as_list(spec.get("options"))]
    )


def _adjust_for_settings(
    roles: frozenset[str], keys: frozenset[str], template: dict[str, Any], servers: dict[str, Any]
) -> frozenset[str]:
    """Settings that switch a capability on or off, and requests that carry the owner's credentials."""
    roles = _agent_switches(roles, keys, template)
    if keys & _FETCHERS_WITH_HEADERS and sends_credentials(template):
        roles |= {PRIVATE}
    if roles & _DATA_STORES and _writes_by_choice(template):
        roles |= {ACTS}
    if MCP in roles and _reads_account(template) and signs_in(template, servers):
        roles |= {PRIVATE}  # a server signed in to an account returns what that account can see
    return roles


def _reads_account(template: dict[str, Any]) -> bool:
    return any(verb_of(name) == "read" for name in _action_names(template))


def _agent_switches(roles: frozenset[str], keys: frozenset[str], template: dict[str, Any]) -> frozenset[str]:
    """Agents whose risky tools stay off until a setting turns them on."""
    if "csvagent" in keys and setting(template, "allow_dangerous_code") is not True:
        roles -= {CODE, OUTBOUND}
    if "openapiagent" in keys and setting(template, "allow_dangerous_requests") is True:
        roles |= {OUTBOUND}
    if "cuga" in keys and setting(template, "browser_enabled") is True:
        roles |= {UNTRUSTED, FETCH, OUTBOUND}
    return roles


def text(mapping: dict[str, Any], key: str) -> str:
    value = mapping.get(key)
    return str(value) if value else ""


def _is_note(raw: dict[str, Any]) -> bool:
    types = (text(raw, "type"), text(as_dict(raw.get("data")), "type"))
    return any(kind.lower() in _NOTE_TYPES for kind in types)


def _node_roles(
    inner: dict[str, Any], class_name: str, type_name: str, keys: frozenset[str], servers: dict[str, Any]
) -> frozenset[str]:
    template = as_dict(inner.get("template"))
    roles = roles_for(
        class_name,
        type_name,
        has_model_input=_has_language_model(inner, template),
        action_names=_action_names(template),
    )
    return _adjust_for_settings(roles, keys, template, servers)


def parse_node(raw: Any, servers: dict[str, Any]) -> FlowNode | None:
    """``servers`` maps an MCP server's name to its saved settings, which Langflow uses before the flow's copy."""
    node_id = _node_id(raw) if isinstance(raw, dict) else ""
    if not node_id or _is_note(raw):
        return None
    data = as_dict(raw.get("data"))
    inner = as_dict(data.get("node"))
    template = as_dict(inner.get("template"))
    type_name, class_name = text(data, "type"), text(as_dict(inner.get("metadata")), "component_class_name")
    class_key, type_key = normalize_component_name(class_name), normalize_component_name(type_name)
    keys = frozenset({class_key, type_key} - {""})
    is_group = bool(as_dict(inner.get("flow")))
    return FlowNode(
        id=node_id,
        name=(text(inner, "display_name") or type_name or node_id)[:_MAX_NAME],
        type_name=type_name,
        class_name=class_name,
        template=template,
        edited=bool(inner.get("edited")),
        roles=frozenset() if is_group else _node_roles(inner, class_name, type_name, keys, servers),
        tool_actions=tuple(row for row in as_list(setting(template, "tools_metadata")) if isinstance(row, dict)),
        keys=keys,
        key=class_key or type_key,
        is_group=is_group,
        tool_mode=bool(inner.get("tool_mode")),
    )


def note_text(raw: Any) -> tuple[str, str] | None:
    if not isinstance(raw, dict) or not _is_note(raw):
        return None
    text = as_dict(as_dict(raw.get("data")).get("node")).get("description")
    return (_node_id(raw) or "note", text) if isinstance(text, str) and text.strip() else None


def _inner_flow(raw: Any) -> dict[str, Any]:
    return as_dict(as_dict(as_dict(as_dict(as_dict(raw).get("data")).get("node")).get("flow")).get("data"))


def with_grouped(raw_nodes: list[Any], raw_edges: list[Any], depth: int = 0) -> tuple[list[Any], list[Any]]:
    """Add the components and connections saved inside group nodes, which hold a flow of their own."""
    nodes, edges = list(raw_nodes), list(raw_edges)
    if depth >= MAX_GROUP_DEPTH:
        return nodes, edges
    for raw in raw_nodes:
        inner = _inner_flow(raw)
        if as_list(inner.get("nodes")):
            grouped = with_grouped(as_list(inner.get("nodes")), as_list(inner.get("edges")), depth + 1)
            nodes.extend(grouped[0])
            edges.extend(grouped[1])
    return nodes, edges


def named_outputs(group: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """The group's outputs that a proxy ties to a component inside: output name to (component, output)."""
    named: dict[str, tuple[str, str]] = {}
    for output in map(as_dict, as_list(as_dict(as_dict(group.get("data")).get("node")).get("outputs"))):
        proxy, name = as_dict(output.get("proxy")), output.get("name")
        if isinstance(name, str) and proxy.get("id"):
            named.setdefault(name, (str(proxy["id"]), text(proxy, "name") or text(proxy, "field") or name))
    return named


def last_inner_node(group: dict[str, Any]) -> str:
    """For an output no proxy names, the inner node that feeds nothing else, as Langflow picks it."""
    inner = _inner_flow(group)
    sources = {str(as_dict(edge).get("source")) for edge in as_list(inner.get("edges"))}
    inner_ids = (_node_id(raw) for raw in as_list(inner.get("nodes")) if isinstance(raw, dict))
    return next((node_id for node_id in inner_ids if node_id and node_id not in sources), "")


# Search, documentation and page servers return public data, whatever key they sign in with.
_PUBLIC_DATA_SERVERS = re.compile(r"\b(brave|exa|context7|fetch)\b")


@dataclass(frozen=True)
class Capabilities:
    """What a flow run through Run Flow does for the flow that runs it."""

    roles: frozenset[str] = frozenset()
    runs_input: frozenset[str] = frozenset()


def _server(template: dict[str, Any], servers: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """The MCP server a component names, and the settings Langflow runs it with: saved ones before the flow's copy."""
    server = as_dict(setting(template, "mcp_server"))
    return server, as_dict(servers.get(text(server, "name"))) or as_dict(server.get("config"))


def public_data_server(template: dict[str, Any], servers: dict[str, Any]) -> bool:
    """Search, documentation and page servers return public data, whatever key they sign in with."""
    server, config = _server(template, servers)
    parts = [text(server, "name"), config.get("url"), config.get("command"), *as_list(config.get("args"))]
    described = " ".join(str(part) for part in parts if part).lower()
    joined = normalize_component_name(described)
    return bool(_PUBLIC_DATA_SERVERS.search(described) or WEB_READERS.search(joined) or PAGE_FETCHERS.search(joined))


def signs_in(template: dict[str, Any], servers: dict[str, Any]) -> bool:
    """An MCP connection to an account: a secret-named header or variable, a login in its URL, or the Headers box."""
    if public_data_server(template, servers):
        return False
    _, config = _server(template, servers)
    pairs = header_pairs({"headers": config.get("headers"), "env": config.get("env")})
    named = any(isinstance(value, str) and value.strip() and is_secret_name(name) for name, value in pairs)
    return named or sends_credentials(template) or bool(url_credentials(text(config, "url")))


def mcp_server_names(flow: dict[str, Any]) -> list[str]:
    """The saved MCP servers the flow's components connect to, by name."""
    raw_nodes, _ = with_grouped(as_list(as_dict(as_dict(flow).get("data")).get("nodes")), [])
    templates = (as_dict(as_dict(as_dict(raw).get("data")).get("node")).get("template") for raw in raw_nodes)
    names = (text(as_dict(setting(as_dict(template), "mcp_server")), "name") for template in templates)
    return list(dict.fromkeys(name for name in names if name))
