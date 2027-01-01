"""Pure field-shape helpers shared by API execution paths.

This module deliberately lives outside ``langflow.api.v1``. Importing a v1
submodule executes ``langflow.api.v1.__init__``, which registers the v1 routers;
low-level execution helpers must not depend on that router initialization path.
"""

from __future__ import annotations

from typing import Any

from lfx.processing.process import _is_protected_proxy_tweak
from lfx.utils.constants import DIRECT_TYPES
from lfx.utils.flow_validation import is_protected_tweak_field

# Field ``type`` values that should be considered for automatic global-variable
# binding. Mirrors what the frontend's ``StrRenderComponent`` actually delegates
# to ``InputGlobalComponent`` -- str-like inputs without options. Other DIRECT_TYPES
# entries (dict, code, table, NestedDict, sortableList, ...) never render the
# global-variable picker, so they are intentionally excluded.
_GLOBAL_VARIABLE_ELIGIBLE_TYPES: frozenset[str] = frozenset({"str"})


def is_protected_global_variable_field(
    node_data: dict[str, Any],
    field_name: str,
    field: Any,
) -> bool:
    """Return whether a template field or its resolved proxy target is protected."""
    raw_component_type = node_data.get("type")
    component_type = raw_component_type if isinstance(raw_component_type, str) else None
    raw_field_type = field.get("type", "") if isinstance(field, dict) else ""
    field_type = raw_field_type if isinstance(raw_field_type, str) else ""
    if field_name in {"_type", "code"} or is_protected_tweak_field(component_type, field_name, field_type):
        return True
    return isinstance(field, dict) and _is_protected_proxy_tweak(node_data, field)


def is_global_variable_eligible_field(
    field: Any,
    field_name: str | None = None,
    component_type: str | None = None,
) -> bool:
    """Return whether a template field can accept an auto-bound global variable."""
    if not isinstance(field, dict):
        return False
    field_type = field.get("type")
    if field_name is not None and (
        field_name in {"_type", "code"}
        or is_protected_tweak_field(
            component_type,
            field_name,
            field_type if isinstance(field_type, str) else "",
        )
    ):
        return False
    # Field must be visible (mirrors frontend rendering gate) and a text-ish input.
    if field.get("show") is False:
        return False
    if field_type not in DIRECT_TYPES or field_type not in _GLOBAL_VARIABLE_ELIGIBLE_TYPES:
        return False
    # Don't clobber an explicit user choice already persisted to the template.
    if field.get("load_from_db") is True:
        return False
    # Only fill empty fields -- never overwrite a real value.
    existing = field.get("value")
    return existing in (None, "")
