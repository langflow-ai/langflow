"""Build an Agent's Tool Catalog rows into tools, as if each row were a node wired into the Tools handle."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pandas as pd

if TYPE_CHECKING:
    from langchain_core.tools import BaseTool

    from lfx.custom.custom_component.component import Component
    from lfx.services.settings.service import SettingsService

CATALOG_ROW_ID_KEY = "tool_catalog_row_id"
# False keeps the tool's schema in every model request when tool search is on; a row without the key is searchable.
SEARCHABLE_KEY = "searchable"
_UNAVAILABLE = (
    "Tool \"{label}\" isn't available here: it isn't installed or your admin has blocked it. "
    "Remove it from the Agent's tools."
)


async def build_catalog_tools(agent: Component, rows: list[Any] | None) -> list[BaseTool]:
    """Return the enabled actions of the enabled rows, each bound to the Agent for the runtime permission check."""
    tools: list[BaseTool] = []
    for row in rows or []:
        if not isinstance(row, dict) or not row.get("id") or not row.get("component_type"):
            msg = "A tool in the Agent's Tool Catalog is malformed. Remove it from the Agent's tools and add it again."
            raise ValueError(msg)
        if row.get("status") is not True:
            continue
        tools.extend(await _build_row_tools(agent, row))
    return tools


async def _build_row_tools(agent: Component, row: dict) -> list[BaseTool]:
    from lfx.utils.flow_validation import CatalogPolicyValidationError, validate_catalog_policy_for_component_type

    component_type = str(row["component_type"])
    label = str(row.get("label") or row.get("display_name") or component_type)
    try:
        validate_catalog_policy_for_component_type(component_type)
    except CatalogPolicyValidationError as exc:
        raise ValueError(_UNAVAILABLE.format(label=label)) from exc
    component_class = await _load_component_class(component_type, label)
    component = component_class(_id=str(row["id"]), **agent.get_base_args())
    # Borrow the Agent's node while resolving, so the run's request variables apply as they do to a node's fields.
    component._vertex = agent.get_vertex()  # noqa: SLF001
    try:
        settings = await _resolve_settings(component, row, label)
    finally:
        component._vertex = None  # noqa: SLF001
    _set_settings(component, settings, label)
    _require_settings(component, label)
    # The permission check reads these: the Agent's graph and node id locate the saved row.
    component._tool_catalog_owner = (agent, str(row["id"]))  # noqa: SLF001
    # Tags not in the saved actions (added by a newer component version) are dropped, so they start OFF;
    # a saved action without a status is OFF too, as the Actions table shows it (wired nodes default it ON).
    actions = [{**a, "status": a.get("status") is True} for a in row.get("actions") or [] if isinstance(a, dict)]
    component.tools_metadata = pd.DataFrame(actions)
    tools = await component.to_toolkit()
    for tool in tools:
        tool.metadata = {
            **(tool.metadata or {}),
            "source_label": label,
            CATALOG_ROW_ID_KEY: str(row["id"]),
            SEARCHABLE_KEY: row.get("searchable") is not False,
        }
    return tools


async def _load_component_class(component_type: str, label: str) -> type[Component]:
    from lfx.custom.custom_component.component import Component
    from lfx.custom.eval import eval_custom_component_code
    from lfx.interface.components import get_and_cache_all_types_dict
    from lfx.services.deps import get_settings_service
    from lfx.upgrade.checker import COMPONENTS_TO_IGNORE_UPDATE
    from lfx.utils.flow_validation import get_component_code_lookups_for_validation

    type_to_code = get_component_code_lookups_for_validation()
    settings_service = get_settings_service()
    if type_to_code is None and settings_service is not None:
        await get_and_cache_all_types_dict(cast("SettingsService", settings_service))
        type_to_code = get_component_code_lookups_for_validation()
    code = (type_to_code or {}).get(component_type)
    # Rows store a registry type, never code, so user-authored components cannot be catalog tools.
    component_class = None
    if code is not None and component_type not in COMPONENTS_TO_IGNORE_UPDATE:
        # Extension types are addressed as ext:<bundle>:<Class>@<slot>; built-in types are the class name.
        class_name = component_type.rpartition(":")[2].partition("@")[0]
        component_class = eval_custom_component_code(code, class_name=class_name, reuse_class=True)
    if component_class is None or not issubclass(component_class, Component):
        raise ValueError(_UNAVAILABLE.format(label=label))
    return component_class


async def _resolve_settings(component: Component, row: dict, label: str) -> dict:
    """Keep the row's values for non-tool_mode inputs; resolve listed keys and untouched load_from_db defaults."""
    from lfx.interface.initialize.loading import update_params_with_load_from_db_fields
    from lfx.run._defaults import resolve_fallback_to_env_vars

    inputs = {i.name: i for i in component.inputs if i.name and not getattr(i, "tool_mode", False)}
    raw_settings = row.get("settings")
    settings = raw_settings if isinstance(raw_settings, dict) else {}
    # A nulled setting (a scrubbed run, a variable that resolved to nothing) is not provided, as on a node.
    params = {key: value for key, value in settings.items() if key in inputs and value is not None}
    listed = row.get("settings_load_from_db")
    variable_fields = [key for key in params if params[key] and isinstance(listed, list) and key in listed]
    # An untouched setting behaves like a freshly dropped node: its default value with its default load_from_db.
    for name, input_ in inputs.items():
        default = input_.value
        if name in params or not (getattr(input_, "load_from_db", False) and isinstance(default, str) and default):
            continue
        if name in settings:
            # Nulled: neither resolve the default's variable nor hand its name to the tool as the value.
            params[name] = ""
        else:
            params[name] = default
            variable_fields.append(name)
    for key in variable_fields:
        msg = f'Tool "{label}" couldn\'t load the global variable for {inputs[key].display_name or key}.'
        try:
            params = await update_params_with_load_from_db_fields(
                component, params, [key], fallback_to_env_vars=resolve_fallback_to_env_vars()
            )
        except ValueError as exc:
            raise ValueError(msg) from exc
        if not params.get(key):
            raise ValueError(msg)
    return params


def _set_settings(component: Component, settings: dict, label: str) -> None:
    """Set the row's settings, naming the tool and field when a value doesn't fit its input."""
    from pydantic import ValidationError

    for key, value in settings.items():
        try:
            component._validate_inputs({key: value})  # noqa: SLF001
        except ValidationError as exc:
            field = component._inputs[key].display_name or key  # noqa: SLF001
            msg = f'Tool "{label}" has an invalid {field}. Open it in the Agent\'s Tools and fix it.'
            raise ValueError(msg) from exc
    component.set_attributes(settings)


def _require_settings(component: Component, label: str) -> None:
    for input_ in component.inputs:
        if input_.name and input_.required and input_.show and not getattr(input_, "tool_mode", False):
            value = getattr(component, input_.name, None)
            if value is None or (isinstance(value, str | list | dict) and not value):
                field = input_.display_name or input_.name
                msg = f'Tool "{label}" needs {field}. Open it in the Agent\'s Tools and fill it in.'
                raise ValueError(msg)
