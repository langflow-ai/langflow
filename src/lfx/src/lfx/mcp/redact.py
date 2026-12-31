"""Sensitive field redaction for component templates.

Provides `is_sensitive_field` for checking field names, and
`redact_template`/`redact_node` utilities for bulk redaction.
"""

from __future__ import annotations

import re

_SENSITIVE_PATTERN = re.compile(
    r"(?:^|[_\-])(?:api[_\-]?key|password|secret|access[_\-]?key|private[_\-]?key|api[_\-]?token|access[_\-]?token)(?:[_\-]|$)",
    re.IGNORECASE,
)


def is_sensitive_field(field_name: str) -> bool:
    """Check if a field name looks like it holds sensitive data.

    Uses word-boundary matching so 'api_key' matches but 'token_count' does not.
    """
    return _SENSITIVE_PATTERN.search(field_name) is not None


def holds_secret(field_name: str, field: object) -> bool:
    """Whether a component field's value is a secret, by its name or because the UI masks it.

    A masked field bound to a global variable holds only the variable's name.
    """
    if is_sensitive_field(field_name):
        return True
    return isinstance(field, dict) and field.get("password") is True and not field.get("load_from_db")


def redact_template(template: dict) -> dict:
    """Return a copy of the template with sensitive field values masked."""
    redacted = {}
    for key, value in template.items():
        if isinstance(value, dict):
            if is_sensitive_field(key) and "value" in value and value["value"]:
                redacted[key] = {**value, "value": "***REDACTED***"}
            else:
                redacted[key] = {**value}
        else:
            redacted[key] = value
    return redacted


def redact_node(node_data: dict) -> dict:
    """Redact sensitive fields in a node's template."""
    result = {**node_data}
    if "node" in result and "template" in result["node"]:
        result = {**result, "node": {**result["node"]}}
        result["node"]["template"] = redact_template(result["node"]["template"])
    return result
