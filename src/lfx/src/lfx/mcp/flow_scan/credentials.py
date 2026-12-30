"""What a component needs from the flow's owner: credentials, files, knowledge bases and MCP servers.

A run started without a key gets none of those from 1.12.0, so a component that needs them does nothing for
whoever started it. A model still runs on the server's own provider keys.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from lfx.mcp.flow_scan.component_roles import FILES, LLM, MCP, is_service
from lfx.mcp.flow_scan.detectors import header_pairs
from lfx.utils.secrets import is_credential_header_name, is_secret_name

if TYPE_CHECKING:
    from lfx.mcp.flow_scan.flow_graph import FlowNode

# A field named for a secret that holds its name, id or hash, not the secret itself.
_POINTER_SUFFIXES = ("_name", "_id", "_hash", "_type", "_path", "_arn")
_OWNER_STORES = frozenset({"knowledge", "knowledgebase", "knowledgeingestion", "knowledgeretrieval", "memorybase"})
# A model's provider key falls back to the server's own; any other credential stays the owner's.
_PROVIDER_KEY = re.compile(r"(api_?key|api_?token|access_key(_id)?|secret_access_key|secret_key)$", re.IGNORECASE)


def setting(template: dict[str, Any], name: str) -> Any:
    spec = template.get(name)
    return spec.get("value") if isinstance(spec, dict) else None


def sends_credentials(template: dict[str, Any], field: str = "headers") -> bool:
    """Headers, or a server's settings, that carry a credential: whoever receives them gets it."""
    return any(
        isinstance(value, str) and value.strip() and (is_secret_name(name) or is_credential_header_name(name))
        for name, value in header_pairs(setting(template, field))
    )


def is_credential_field(name: str, spec: dict[str, Any]) -> bool:
    """A field Langflow masks, or one flow export treats as a secret by its name."""
    if spec.get("password") or spec.get("_input_type") == "SecretStrInput":
        return True
    return is_secret_name(name) and not name.lower().endswith(_POINTER_SUFFIXES)


def _needs_credential(name: str, spec: Any) -> bool:
    """A credential the component holds or requires; an optional one left empty is skipped when it runs."""
    if not isinstance(spec, dict):
        return False
    value = spec.get("value")
    if spec.get("_input_type") == "ConnectionRefInput":
        return bool(value) or bool(spec.get("required"))
    needed = bool(spec.get("required")) or (isinstance(value, str) and bool(value.strip()))
    return needed and is_credential_field(name, spec)


def needs_owner(node: FlowNode) -> bool:
    """The component works only with the owner's credentials, files, knowledge bases or MCP servers.

    Runs without a key get none of those from 1.12.0. A model still runs on the server's own provider keys, and
    the File System tool works in a workspace that runs without a key share.
    """
    if "filesystemtool" in node.keys:
        return False
    if {FILES, MCP} & node.roles or node.keys & _OWNER_STORES or is_service(node.class_name, node.type_name):
        return True
    if sends_credentials(node.template):
        return True
    model = LLM in node.roles
    return any(
        _needs_credential(name, spec) and not (model and _PROVIDER_KEY.search(name))
        for name, spec in node.template.items()
    )
