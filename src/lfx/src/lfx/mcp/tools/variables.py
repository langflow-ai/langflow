"""Bind component fields to global variables by name, so a secret never passes through the agent.

Only fields that declare ``load_from_db`` can hold a global variable; the
runtime resolves the variable's value when the flow runs.
"""

from __future__ import annotations

from typing import Any

from lfx.mcp.tools._common import ToolInputError
from lfx.mcp.tools.catalog import fetch_variable_names


async def check_variable_bindings(
    template: dict[str, Any], bindings: dict[str, str], literal_fields: set[str]
) -> dict[str, str]:
    """Validate ``{field: variable_name}`` against the component and the caller's variables."""
    if not isinstance(bindings, dict) or not bindings:
        msg = "use_variable must map field names to global variable names"
        raise ToolInputError(msg)
    clashes = sorted(set(bindings) & literal_fields)
    if clashes:
        msg = f"Fields cannot be set in both params and use_variable: {clashes}"
        raise ToolInputError(msg)
    for field, variable in bindings.items():
        field_def = template.get(field)
        if not isinstance(field_def, dict):
            msg = f"Field '{field}' does not exist on this component"
            raise ToolInputError(msg)
        if "load_from_db" not in field_def:
            msg = f"Field '{field}' cannot hold a global variable; set it with params instead"
            raise ToolInputError(msg)
        if not isinstance(variable, str) or not variable.strip():
            msg = f"Variable name for '{field}' must be a non-empty string"
            raise ToolInputError(msg)
    known = {item["name"] for item in await fetch_variable_names()}
    missing = sorted({name.strip() for name in bindings.values()} - known)
    if missing:
        msg = f"Unknown global variables: {missing}. Create them in Langflow Settings > Global Variables."
        raise ToolInputError(msg)
    return {field: variable.strip() for field, variable in bindings.items()}


def apply_variable_bindings(template: dict[str, Any], bindings: dict[str, str]) -> None:
    """Point each field at its global variable: the value is the name, resolved at run time."""
    for field, variable in bindings.items():
        field_def = template[field]
        field_def["value"] = variable
        field_def["load_from_db"] = True
