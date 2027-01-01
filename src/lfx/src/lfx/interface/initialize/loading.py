from __future__ import annotations

import inspect
import warnings
from typing import TYPE_CHECKING, Any

import orjson
from pydantic import PydanticDeprecatedSince20, SecretStr

from lfx.custom.eval import eval_custom_component_code
from lfx.log.logger import logger
from lfx.schema.artifact import get_artifact_type, post_process_raw
from lfx.schema.data import Data
from lfx.services.deps import get_settings_service, session_scope
from lfx.services.session import NoopSession
from lfx.services.variable.exceptions import RuntimeVariableError
from lfx.utils.env_var_security import safe_getenv
from lfx.utils.flow_validation import is_protected_tweak_field
from lfx.utils.secrets import unwrap_secret_value

TABLE_LOAD_FROM_DB_FIELDS = "__load_from_db_fields"

if TYPE_CHECKING:
    from lfx.custom.custom_component.component import Component
    from lfx.custom.custom_component.custom_component import CustomComponent
    from lfx.graph.vertex.base import Vertex

    # This is forward declared to avoid circular import
    class EventManager:
        pass


def instantiate_class(
    vertex: Vertex,
    user_id=None,
    event_manager: EventManager | None = None,
) -> Any:
    """Instantiate class from module type and key, and params."""
    vertex_type = vertex.vertex_type
    base_type = vertex.base_type
    logger.debug(f"Instantiating {vertex_type} of type {base_type}")

    if not base_type:
        msg = "No base type provided for vertex"
        raise ValueError(msg)

    from lfx.utils.flow_validation import resolve_trusted_code_for_build

    custom_params = get_params(vertex.params)
    code = custom_params.pop("code")
    # Restricted-mode hardening (allow_custom_components=False): exec the server's trusted copy
    # keyed by this code's hash, never the node's stored bytes, to close the 48-bit hash-collision
    # RCE on the authenticated build path. No-op in permissive mode (the default).
    from lfx.services.authorization import PUBLIC_ANONYMOUS_ACTOR_ID

    code = resolve_trusted_code_for_build(
        code,
        public_execution=str(user_id) == str(PUBLIC_ANONYMOUS_ACTOR_ID),
    )
    class_object: type[CustomComponent | Component] = eval_custom_component_code(
        code, class_name=_component_class_name(vertex), reuse_class=True
    )
    custom_component: CustomComponent | Component = class_object(
        _user_id=user_id,
        _parameters=custom_params,
        _vertex=vertex,
        _tracing_service=None,
        _id=vertex.id,
    )
    if hasattr(custom_component, "set_event_manager"):
        custom_component.set_event_manager(event_manager)
    return custom_component, custom_params


def _component_class_name(vertex: Vertex) -> str:
    """Class name a node refers to; extension types are addressed as ``ext:<bundle>:<Class>@<slot>``.

    The node's own ``type`` comes first because tool mode swaps ``vertex_type`` for the template's base type.
    """
    data = getattr(vertex, "data", None) or {}
    node_type = data.get("type") or vertex.vertex_type
    if node_type == "CustomComponent":
        from lfx.graph.flow_builder.component import FLOW_BUILDER_REGISTRY_TYPE_KEY

        registry_type = data.get(FLOW_BUILDER_REGISTRY_TYPE_KEY)
        metadata = (data.get("node") or {}).get("metadata")
        class_name = metadata.get("component_class_name") if isinstance(metadata, dict) else None
        if isinstance(class_name, str) and class_name:
            node_type = class_name
        elif isinstance(registry_type, str) and registry_type:
            node_type = registry_type
    if node_type.startswith("ext:"):
        return node_type.rpartition(":")[2].partition("@")[0]
    return node_type


async def get_instance_results(
    custom_component,
    custom_params: dict,
    vertex: Vertex,
    *,
    fallback_to_env_vars: bool = False,
    base_type: str = "component",
):
    """Build a component within trusted message and attachment scopes, then restore them."""
    custom_params = await update_params_with_load_from_db_fields(
        custom_component,
        custom_params,
        vertex.load_from_db_fields,
        fallback_to_env_vars=fallback_to_env_vars,
    )
    from lfx.graph.vertex.vertex_types import ComponentVertex
    from lfx.memory.flow_context import (
        coerce_flow_id,
        reset_current_flow_id,
        reset_current_message_execution_principal,
        reset_current_message_executor_id,
        reset_current_message_owner_id,
        reset_messages_persist,
        resolve_message_owner_id,
        set_current_flow_id,
        set_current_message_execution_principal,
        set_current_message_executor_id,
        set_current_message_owner_id,
        set_messages_persist,
        should_persist_messages,
    )
    from lfx.utils.file_path_security import component_file_access_scopes, file_access_scope

    graph = getattr(vertex, "graph", None)
    flow_id = getattr(graph, "flow_id", None)
    # Always bind — including None — so a graph without flow_id shadows any outer
    # flow scope instead of inheriting it (nested runs without a flow fail closed).
    flow_scope_token = set_current_flow_id(flow_id)
    owner_id = resolve_message_owner_id(graph)
    owner_scope_token = set_current_message_owner_id(owner_id)
    executor_scope_token = set_current_message_executor_id(coerce_flow_id(getattr(graph, "user_id", None)))
    principal_scope_token = set_current_message_execution_principal(getattr(graph, "execution_principal", None))
    # Bind the run's message-persistence flag here too (defaults True) so
    # astore_message can skip the DB write for an anonymous serving run. Reading it
    # off the graph and binding in the component's own task sidesteps any
    # cross-task ContextVar propagation concern. The binding is monotonically
    # restrictive: an ephemeral outer run can never be re-enabled from inside —
    # nested graphs built with Graph.from_payload (Run Flow, Sub Flow, Flow as
    # Tool, A2A) default persist_messages=True and would otherwise overwrite the
    # outer run's no-persist decision.
    persist_token = set_messages_persist(
        should_persist_messages()
        and bool(getattr(graph, "persist_messages", True))
        and coerce_flow_id(flow_id) is not None
        and owner_id is not None
    )
    try:
        with file_access_scope(component_file_access_scopes(custom_component)), warnings.catch_warnings():
            warnings.filterwarnings("ignore", category=PydanticDeprecatedSince20)
            if base_type == "custom_components":
                return await build_custom_component(params=custom_params, custom_component=custom_component)
            if base_type == "component":
                result = await build_component(params=custom_params, custom_component=custom_component)
                if isinstance(vertex, ComponentVertex):
                    await vertex.capture_shared_message_streams(custom_component, result[1])
                return result
            msg = f"Base type {base_type} not found."
            raise ValueError(msg)
    finally:
        reset_current_flow_id(flow_scope_token)
        reset_current_message_owner_id(owner_scope_token)
        reset_current_message_executor_id(executor_scope_token)
        reset_current_message_execution_principal(principal_scope_token)
        reset_messages_persist(persist_token)


def get_params(vertex_params):
    params = vertex_params
    params = convert_params_to_sets(params)
    params = convert_kwargs(params)
    return params.copy()


def convert_params_to_sets(params):
    """Convert certain params to sets."""
    if "allowed_special" in params:
        params["allowed_special"] = set(params["allowed_special"])
    if "disallowed_special" in params:
        params["disallowed_special"] = set(params["disallowed_special"])
    return params


def convert_kwargs(params):
    # Loop through items to avoid repeated lookups
    items_to_remove = []
    for key, value in params.items():
        if ("kwargs" in key or "config" in key) and isinstance(value, str):
            try:
                params[key] = orjson.loads(value)
            except orjson.JSONDecodeError:
                items_to_remove.append(key)

    # Remove invalid keys outside the loop to avoid modifying dict during iteration
    for key in items_to_remove:
        params.pop(key, None)

    return params


def cell_load_from_db(row_metadata: Any, column_name: str) -> bool | None:
    """A row's own ``load_from_db`` choice for one column; None when the row records none."""
    if isinstance(row_metadata, dict):
        return bool(row_metadata[column_name]) if column_name in row_metadata else None
    if isinstance(row_metadata, list):
        return column_name in row_metadata
    return None


def _no_env_fallback(custom_component) -> bool:
    """Whether the running graph forbids resolving a variable from process-wide os.environ."""
    graph = getattr(custom_component, "graph", None)
    context = getattr(graph, "context", None) if graph is not None else None
    return bool(context and context.get("no_env_fallback"))


def _bound_value_without_database(name: str, context, *, no_env_fallback: bool):
    """A bound table cell's or dict entry's value from the request, else the environment."""
    request_variables = (context or {}).get("request_variables") or {}
    if name in request_variables:
        return request_variables[name]
    return None if no_env_fallback else safe_getenv(name)


def _load_structured_from_env_vars(params, field: str, context, *, no_env_fallback: bool, custom_component=None):
    """Resolve the cells a saved flow bound in a table or dict field when no database is configured.

    Saving a flow moves a typed credential into a variable and leaves its name in the cell, so
    without this the name itself would be sent as the header value.
    """
    kind, _, field_name = field.partition(":")
    if kind == "table":
        columns = params.pop(f"{field_name}_load_from_db_columns", [])
        rows = params.get(field_name)
        if not isinstance(rows, list):
            return params
        resolved_rows = []
        for row in rows:
            if not isinstance(row, dict):
                resolved_rows.append(row)
                continue
            updated = dict(row)
            row_fields = updated.pop(TABLE_LOAD_FROM_DB_FIELDS, None)
            for column in columns:
                bound = cell_load_from_db(row_fields, column)
                name = updated.get(column)
                if bound is False or not isinstance(name, str) or not name:
                    continue
                value = _bound_value_without_database(name, context, no_env_fallback=no_env_fallback)
                if value is not None:
                    updated[column] = _unwrap_bound_secret(custom_component, value, table_field=field_name)
                elif bound is True:
                    updated[column] = None
            resolved_rows.append(updated)
        params[field_name] = resolved_rows
    elif kind == "dict":
        keys = params.pop(f"{field_name}_load_from_db_keys", [])
        entries = params.get(field_name)
        if isinstance(entries, dict):
            resolved = dict(entries)
            for key in keys:
                name = resolved.get(key)
                if isinstance(name, str) and name:
                    value = _bound_value_without_database(name, context, no_env_fallback=no_env_fallback)
                    resolved[key] = _unwrap_bound_secret(custom_component, value)
            params[field_name] = resolved
    return params


def load_from_env_vars(
    params, load_from_db_fields, context=None, *, component_type: str | None = None, custom_component=None
):
    no_env_fallback = bool(context and context.get("no_env_fallback"))
    for field in load_from_db_fields:
        if field.startswith(("table:", "dict:")):
            params = _load_structured_from_env_vars(
                params, field, context, no_env_fallback=no_env_fallback, custom_component=custom_component
            )
            continue
        if field not in params or not params[field]:
            continue
        variable_name = params[field]
        key = None

        # Check request_variables in context first
        if context and "request_variables" in context and not is_protected_tweak_field(component_type, field):
            request_variables = context["request_variables"]
            if variable_name in request_variables:
                key = request_variables[variable_name]
                logger.debug(f"Found context override for variable '{variable_name}'")

        if key is None:
            if no_env_fallback:
                logger.warning(
                    f"Variable '{variable_name}' not found in request_variables and "
                    f"env fallback is disabled. Setting to None."
                )
            else:
                # safe_getenv refuses server-reserved / sensitive names so a tenant cannot
                # name LANGFLOW_SECRET_KEY / DATABASE_URL etc. and exfiltrate it via the flow.
                key = safe_getenv(variable_name)
                if key:
                    logger.info(f"Using environment variable {variable_name} for {field}")
                else:
                    logger.error(f"Environment variable {variable_name} is not set.")
                    logger.warning(f"Could not get value for {field}. Setting it to None.")

        params[field] = key
    return params


def _unwrap_bound_secret(
    custom_component: CustomComponent | None, value: Any, *, table_field: str | None = None
) -> Any:
    # Every value a binding resolves is registered for masking: the environment and the
    # request hand back a plain str, not SecretStr, and a credential is no less one for that.
    raw_value = unwrap_secret_value(value)
    if isinstance(raw_value, str) and raw_value:
        from lfx.custom.custom_component.component import Component

        if isinstance(custom_component, Component):
            custom_component.register_secret_value(raw_value)
            # Opt in per table. Older saved components expect a plain string here.
            if table_field and table_field in getattr(type(custom_component), "secret_table_fields", ()):
                return SecretStr(raw_value)
    return raw_value


async def update_table_params_with_load_from_db_fields(
    custom_component: CustomComponent,
    params: dict,
    table_field_name: str,
    *,
    fallback_to_env_vars: bool = False,
) -> dict:
    """Update table parameters with load_from_db column values."""
    # Get the table data and column metadata
    table_data = params.get(table_field_name, [])
    metadata_key = f"{table_field_name}_load_from_db_columns"
    load_from_db_columns = params.pop(metadata_key, [])

    if not table_data or not load_from_db_columns:
        return params

    # Extract context once for use throughout the function
    context = None
    if hasattr(custom_component, "graph") and hasattr(custom_component.graph, "context"):
        context = custom_component.graph.context
    # Honor the same no-env-fallback contract as load_from_env_vars so a served flow under
    # no_env_fallback never resolves table columns from process-wide os.environ.
    no_env_fallback = bool(context and context.get("no_env_fallback"))

    async with session_scope() as session:
        settings_service = get_settings_service()
        is_noop_session = isinstance(session, NoopSession) or (
            settings_service and settings_service.settings.use_noop_database
        )

        # Process each row in the table
        updated_table_data = []
        for row in table_data:
            if not isinstance(row, dict):
                updated_table_data.append(row)
                continue

            updated_row = row.copy()
            row_load_from_db_fields = updated_row.pop(TABLE_LOAD_FROM_DB_FIELDS, None)

            # Process each column that needs database loading
            for column_name in load_from_db_columns:
                if column_name not in updated_row:
                    continue

                should_load_from_db = cell_load_from_db(row_load_from_db_fields, column_name)
                if should_load_from_db is False:
                    continue

                # The column value should be the name of the global variable to lookup
                variable_name = updated_row[column_name]
                if not variable_name:
                    continue

                try:
                    if is_noop_session:
                        # Fallback to environment variables
                        key = None
                        # Check request_variables first
                        if context and "request_variables" in context:
                            request_variables = context["request_variables"]
                            if variable_name in request_variables:
                                key = request_variables[variable_name]
                                logger.debug(f"Found context override for variable '{variable_name}'")

                        if key is None and not no_env_fallback:
                            key = safe_getenv(variable_name)
                            if key:
                                logger.info(
                                    f"Using environment variable {variable_name} for table column {column_name}"
                                )
                            else:
                                logger.error(f"Environment variable {variable_name} is not set.")
                    else:
                        # Load from database
                        key = await custom_component.get_variable(
                            name=variable_name, field=f"{table_field_name}.{column_name}", session=session
                        )

                except RuntimeVariableError:
                    raise
                except ValueError as e:
                    if "User id is not set" in str(e):
                        raise
                    logger.debug(str(e))
                    key = None

                # If we couldn't get from database and fallback is enabled, try environment
                if fallback_to_env_vars and key is None and not no_env_fallback:
                    key = safe_getenv(variable_name)
                    if key:
                        logger.info(f"Using environment variable {variable_name} for table column {column_name}")
                    else:
                        logger.error(f"Environment variable {variable_name} is not set.")

                if key is None:
                    if should_load_from_db is None:
                        logger.debug(
                            "Could not get global variable %s for table column %s. Keeping the literal value.",
                            variable_name,
                            column_name,
                        )
                    else:
                        updated_row[column_name] = None
                        logger.warning(
                            f"Could not get value for {variable_name} in table column {column_name}. "
                            "Setting it to None."
                        )
                else:
                    updated_row[column_name] = _unwrap_bound_secret(custom_component, key, table_field=table_field_name)

            updated_table_data.append(updated_row)

        params[table_field_name] = updated_table_data
        return params


async def update_dict_params_with_load_from_db_keys(
    custom_component: CustomComponent,
    params: dict,
    dict_field_name: str,
    session,
    *,
    fallback_to_env_vars: bool = False,
) -> dict:
    """Resolve the dict entries a saved flow bound to a variable, as table cells are resolved."""
    keys = params.pop(f"{dict_field_name}_load_from_db_keys", [])
    entries = params.get(dict_field_name)
    if not isinstance(entries, dict) or not keys:
        return params
    resolved = dict(entries)
    for key in keys:
        name = resolved.get(key)
        if not isinstance(name, str) or not name:
            continue
        try:
            value = await custom_component.get_variable(name=name, field=f"{dict_field_name}.{key}", session=session)
        except RuntimeVariableError:
            raise
        except ValueError as e:
            if "User id is not set" in str(e):
                raise
            logger.debug(str(e))
            value = None
        if value is None and fallback_to_env_vars and not _no_env_fallback(custom_component):
            value = safe_getenv(name)
        if value is None:
            logger.warning(f"Could not get value for {name} in dict entry {dict_field_name}.{key}. Setting it to None.")
        # Revealed for the same reason as a table cell; see update_table_params_with_load_from_db_fields.
        resolved[key] = _unwrap_bound_secret(custom_component, value)
    params[dict_field_name] = resolved
    return params


async def update_params_with_load_from_db_fields(
    custom_component: CustomComponent,
    params,
    load_from_db_fields,
    *,
    fallback_to_env_vars=False,
    allow_missing: bool = False,
):
    async with session_scope() as session:
        settings_service = get_settings_service()
        is_noop_session = isinstance(session, NoopSession) or (
            settings_service and settings_service.settings.use_noop_database
        )
        if is_noop_session:
            logger.debug("Loading variables from environment variables because database is not available.")
            context = None
            if hasattr(custom_component, "graph") and hasattr(custom_component.graph, "context"):
                context = custom_component.graph.context
            return load_from_env_vars(
                params,
                load_from_db_fields,
                context=context,
                component_type=type(custom_component).__name__,
                custom_component=custom_component,
            )
        for field in load_from_db_fields:
            # Check if this is a table field (using our naming convention)
            if field.startswith("dict:"):
                params = await update_dict_params_with_load_from_db_keys(
                    custom_component, params, field[5:], session, fallback_to_env_vars=fallback_to_env_vars
                )
            elif field.startswith("table:"):
                table_field_name = field[6:]  # Remove "table:" prefix
                params = await update_table_params_with_load_from_db_fields(
                    custom_component,
                    params,
                    table_field_name,
                    fallback_to_env_vars=fallback_to_env_vars,
                )
            else:
                # Handle regular field-level load_from_db
                if field not in params or not params[field]:
                    continue

                try:
                    key = await custom_component.get_variable(name=params[field], field=field, session=session)
                except RuntimeVariableError:
                    raise
                except ValueError as e:
                    if "User id is not set" in str(e):
                        raise
                    if "variable not found." in str(e) and not fallback_to_env_vars and not allow_missing:
                        raise
                    logger.debug(str(e))
                    key = None

                if fallback_to_env_vars and key is None:
                    key = safe_getenv(params[field])
                    if key:
                        logger.info(f"Using environment variable {params[field]} for {field}")
                    else:
                        logger.error(f"Environment variable {params[field]} is not set.")

                params[field] = key if key is not None else None
                if key is None:
                    logger.warning(f"Could not get value for {field}. Setting it to None.")

        return params


async def build_component(
    params: dict,
    custom_component: Component,
):
    # Now set the params as attributes of the custom_component
    custom_component.set_attributes(params)
    build_results, artifacts = await custom_component.build_results()

    return custom_component, build_results, artifacts


async def build_custom_component(params: dict, custom_component: CustomComponent):
    params.pop("code", None)
    if "retriever" in params and hasattr(params["retriever"], "as_retriever"):
        params["retriever"] = params["retriever"].as_retriever()

    # Determine if the build method is asynchronous
    is_async = inspect.iscoroutinefunction(custom_component.build)

    # New feature: the component has a list of outputs and we have
    # to check the vertex.edges to see which is connected (coulb be multiple)
    # and then we'll get the output which has the name of the method we should call.
    # the methods don't require any params because they are already set in the custom_component
    # so we can just call them

    if is_async:
        # Await the build method directly if it's async
        build_result = await custom_component.build(**params)
    else:
        # Call the build method directly if it's sync
        build_result = custom_component.build(**params)
    custom_repr = custom_component.custom_repr()
    if custom_repr is None and isinstance(build_result, dict | Data | str):
        custom_repr = build_result
    if not isinstance(custom_repr, str):
        custom_repr = str(custom_repr)
    raw = custom_component.repr_value
    if hasattr(raw, "data") and raw is not None:
        raw = raw.data

    elif hasattr(raw, "model_dump") and raw is not None:
        raw = raw.model_dump()
    if raw is None and isinstance(build_result, dict | Data | str):
        raw = build_result.data if isinstance(build_result, Data) else build_result

    artifact_type = get_artifact_type(custom_component.repr_value or raw, build_result)
    raw = post_process_raw(raw, artifact_type)
    artifact = {"repr": custom_repr, "raw": raw, "type": artifact_type}

    if custom_component.get_vertex() is not None:
        custom_component.set_artifacts({custom_component.get_vertex().outputs[0].get("name"): artifact})
        custom_component.set_results({custom_component.get_vertex().outputs[0].get("name"): build_result})
        return custom_component, build_result, artifact

    msg = "Custom component does not have a vertex"
    raise ValueError(msg)
