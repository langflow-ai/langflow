"""Build an Agent's Tool Catalog rows into tools, as if each row were a node wired into the Tools handle."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pandas as pd

if TYPE_CHECKING:
    from langchain_core.tools import BaseTool

    from lfx.custom.custom_component.component import Component
    from lfx.services.settings.service import SettingsService

CATALOG_ROW_ID_KEY = "tool_catalog_row_id"
CREATED_KIND = "created"
_UNAVAILABLE = (
    "Tool \"{label}\" isn't available here: it isn't installed or your admin has blocked it. "
    "Remove it from the Agent's tools."
)
_NOT_IN_PROJECT = "Tool \"{label}\" isn't available in this project. Remove it from the Agent's tools."


async def build_catalog_tools(agent: Component, rows: list[Any] | None) -> list[BaseTool]:
    """Return the enabled actions of the enabled rows, each bound to the Agent for the runtime permission check."""
    tools: list[BaseTool] = []
    for row in rows or []:
        kind = (row.get("kind") or "component") if isinstance(row, dict) else None
        # A created row names a project tool by id; a component row names a registry type.
        key = "tool_id" if kind == CREATED_KIND else "component_type"
        if kind not in {"component", CREATED_KIND} or not row.get("id") or not row.get(key):
            msg = "A tool in the Agent's Tool Catalog is malformed. Remove it from the Agent's tools and add it again."
            raise ValueError(msg)
        if row.get("status") is not True:
            continue
        build = _build_created_row_tools if kind == CREATED_KIND else _build_row_tools
        tools.extend(await build(agent, row))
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
    settings = await _resolve_with_agent_vertex(agent, component, row, label)
    return await _finish_row_tools(agent, component, row, settings, label)


async def _build_created_row_tools(agent: Component, row: dict) -> list[BaseTool]:
    """Build a project's created tool from its stored definition: fixed fields set, "model" fields in the schema."""
    from lfx.base.tools.component_tool import ComponentStructuredTool
    from lfx.custom.custom_component.component import Component
    from lfx.custom.eval import eval_custom_component_code
    from lfx.io.schema import create_input_schema
    from lfx.utils.flow_validation import resolve_trusted_code_for_build

    label = str(row.get("label") or row.get("display_name") or row["tool_id"])
    definition = await _load_created_definition(agent, row, label)
    if definition is None:
        return []
    # The host already ran this code through the canvas-node checks; restricted mode still swaps in trusted bytes.
    component_class = eval_custom_component_code(resolve_trusted_code_for_build(str(definition["code"])))
    if component_class is None or not issubclass(component_class, Component):
        raise ValueError(_NOT_IN_PROJECT.format(label=label))
    component = component_class(_id=str(row["id"]), **agent.get_base_args())
    fields = definition.get("fields") or {}
    template = definition.get("template") or {}
    model_fields = {name for name, spec in fields.items() if spec == "model"}
    for input_ in component.inputs:
        # An input type without Tool Mode (secrets, handles) can't be a "model" field.
        if hasattr(input_, "tool_mode"):
            setattr(input_, "tool_mode", input_.name in model_fields)  # noqa: B010 - not every input type declares it
    fixed = {i.name: template.get(i.name) or {} for i in component.inputs if i.name and i.name not in model_fields}
    stored = {
        "settings": {name: field.get("value") for name, field in fixed.items() if "value" in field},
        "settings_load_from_db": [name for name, field in fixed.items() if field.get("load_from_db")],
    }
    settings = await _resolve_with_agent_vertex(agent, component, stored, label)
    component._created_tool_digest = str(definition["digest"])  # noqa: SLF001
    component._created_tool_fixed_fields = frozenset(fixed)  # noqa: SLF001
    # The definition names the tools, so a row's saved action names and descriptions don't apply.
    actions = [
        {**{k: v for k, v in a.items() if k != "description"}, "name": (a.get("tags") or [a.get("name")])[0]}
        for a in _dict_actions(row)
    ]
    tools = await _finish_row_tools(agent, component, {**row, "actions": actions}, settings, label)
    schema = create_input_schema([i for i in component.inputs if getattr(i, "tool_mode", False)])
    name, description = str(definition["name"]), str(definition.get("description") or "")
    taken: set[str] = set()
    for tool in tools:
        tool.name = name if len(tools) == 1 else _output_tool_name(name, tool.name, taken)
        tool.description = description if len(tools) == 1 else f"{description} Output details: {tool.description}"
        if isinstance(tool, ComponentStructuredTool):
            # Without "model" fields Tool Mode would expose every input; the schema holds only the "model" ones.
            tool.args_schema = schema
            tool.capture_policy()
    return tools


def _output_tool_name(name: str, tool_name: str, taken: set[str]) -> str:
    """Name one of several output tools ``<name>_<tool>``, within the provider limit and unique in its tool."""
    from lfx.base.tools.component_tool import _MAX_TOOL_NAME_LENGTH as MAX_LENGTH

    # Shorten the created name first: the output's own name is what tells the tools apart.
    base = f"{name[: max(1, MAX_LENGTH - len(tool_name) - 1)]}_{tool_name}"[:MAX_LENGTH]
    candidate, ordinal = base, 2
    while candidate in taken:
        suffix = f"_{ordinal}"
        candidate, ordinal = f"{base[: MAX_LENGTH - len(suffix)]}{suffix}", ordinal + 1
    taken.add(candidate)
    return candidate


async def _load_created_definition(agent: Component, row: dict, label: str) -> dict | None:
    """Return the row's stored definition, or None on a public run, which never gets the owner's project tools."""
    from lfx.graph.graph.base import Graph
    from lfx.log.logger import logger
    from lfx.services.deps import get_auth_service

    graph = getattr(agent, "graph", None)
    auth = get_auth_service()
    definition = None
    # Public runs execute under a virtual flow id; the Agent runs with its other tools.
    if isinstance(graph, Graph) and graph.source_flow_id:
        await logger.adebug("Public run: skipped created tool row %s", row.get("id"))
        return None
    if isinstance(graph, Graph) and auth is not None and graph.flow_id and graph.runs_stored_flow:
        definition = await auth.get_created_tool(
            flow_id=str(graph.flow_id),
            tool_id=str(row["tool_id"]),
            user_id=graph.user_id,
            principal=getattr(graph, "execution_principal", None),
        )
    if not isinstance(definition, dict) or not definition.get("code") or not definition.get("digest"):
        raise ValueError(_NOT_IN_PROJECT.format(label=label))
    return definition


def _dict_actions(row: dict) -> list[dict]:
    return [a for a in row.get("actions") or [] if isinstance(a, dict)]


async def _resolve_with_agent_vertex(agent: Component, component: Component, row: dict, label: str) -> dict:
    # Borrow the Agent's node while resolving, so the run's request variables apply as they do to a node's fields.
    component._vertex = agent.get_vertex()  # noqa: SLF001
    try:
        return await _resolve_settings(component, row, label)
    finally:
        component._vertex = None  # noqa: SLF001


async def _finish_row_tools(
    agent: Component, component: Component, row: dict, settings: dict, label: str
) -> list[BaseTool]:
    _set_settings(component, settings, label)
    _require_settings(component, label)
    # The permission check reads these: the Agent's graph and node id locate the saved row.
    component._tool_catalog_owner = (agent, str(row["id"]))  # noqa: SLF001
    # Tags not in the saved actions (added by a newer component version) are dropped, so they start OFF;
    # a saved action without a status is OFF too, as the Actions table shows it (wired nodes default it ON).
    actions = [{**a, "status": a.get("status") is True} for a in _dict_actions(row)]
    component.tools_metadata = pd.DataFrame(actions)
    tools = await component.to_toolkit()
    for tool in tools:
        tool.metadata = {**(tool.metadata or {}), "source_label": label, CATALOG_ROW_ID_KEY: str(row["id"])}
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
