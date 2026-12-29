"""Flow helper functions for lfx package."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from pydantic import BaseModel, Field, create_model

from lfx.log.logger import logger
from lfx.schema.schema import INPUT_FIELD_NAME

if TYPE_CHECKING:
    from collections.abc import Mapping

    from lfx.graph.graph.base import Graph
    from lfx.graph.schema import RunOutputs
    from lfx.graph.vertex.base import Vertex
    from lfx.schema.data import Data
    from lfx.services.authorization.base import ExecutionPrincipal


def get_flow_inputs(graph: Graph) -> list[Vertex]:
    """Retrieves the flow inputs from the given graph.

    Args:
        graph (Graph): The graph object representing the flow.

    Returns:
        List[Vertex]: A list of input vertices.
    """
    return [vertex for vertex in graph.vertices if vertex.is_input]


def build_schema_from_inputs(name: str, inputs: list[Vertex]) -> type[BaseModel]:
    """Builds a schema from the given inputs.

    Args:
        name (str): The name of the schema.
        inputs (List[Vertex]): A list of Vertex objects representing the inputs.

    Returns:
        BaseModel: The schema model.
    """
    fields = {}
    for input_ in inputs:
        field_name = input_.display_name.lower().replace(" ", "_")
        description = input_.description
        fields[field_name] = (str, Field(default="", description=description))
    return create_model(name, **fields)


def get_arg_names(inputs: list[Vertex]) -> list[dict[str, str]]:
    """Returns a list of dictionaries containing the component name and its corresponding argument name.

    Args:
        inputs (List[Vertex]): A list of Vertex objects representing the inputs.

    Returns:
        List[dict[str, str]]: A list of dictionaries, where each dictionary contains the component name and its
            argument name.
    """
    return [
        {"component_name": input_.display_name, "arg_name": input_.display_name.lower().replace(" ", "_")}
        for input_ in inputs
    ]


async def list_flows(*, user_id: str | None = None) -> list[Data]:
    """List flows for a user.

    In lfx, this is a stub that returns an empty list since we don't have
    a database backend by default.

    Args:
        user_id: The user ID to list flows for.

    Returns:
        List of flow data objects.
    """
    if not user_id:
        msg = "Session is invalid"
        raise ValueError(msg)

    # In lfx, we don't have a database backend by default
    # This is a stub implementation
    logger.warning("list_flows called but lfx doesn't have database backend by default")
    return []


async def list_flows_by_flow_folder(
    *,
    user_id: str | None = None,
    flow_id: str | None = None,
    order_params: dict | None = {"column": "updated_at", "direction": "desc"},  # noqa: B006, ARG001
) -> list[Data]:
    """Lists flows for the given user and in the same folder as the specified flow.

    Retrieves all flows belonging to the given user and identified by user_id
    that belong to the same folder as the flow identified by flow_id if the flow belongs to the user.

    Optionally accepts a dictionary of order parameters
    to order the flows by the specified column and direction.
    Default order column is "updated_at" and default order direction is "desc".

    In lfx, this is a stub that returns an empty list since we don't have
    a database backend by default.

    Args:
        user_id (str | None, optional): The user ID to list flows for. Defaults to None.
        flow_id (str | None, optional): The flow ID to list flows in the same folder as. Defaults to None.
        order_params (dict | None, optional): Parameters for ordering the flows.
        Defaults to {"column": "updated_at", "direction": "desc"}.
            - column: The column to order by. Defaults to "updated_at".
            - direction: The direction to order by. Defaults to "desc".

    Returns:
        list[Data]: List of flows in the same folder as the flow identified by flow_id.

    Raises:
        ValueError: If user_id is not provided.
        ValueError: If Flow ID is not provided.
    """
    return await _list_flows_in_flow_folder(user_id=user_id, flow_id=flow_id, a2a_only=False)


async def _list_flows_in_flow_folder(*, user_id: str | None, flow_id: str | None, a2a_only: bool) -> list[Data]:
    """Stub mirror of ``langflow.helpers.flow._list_flows_in_flow_folder``.

    Validates its arguments the same way the real implementation does, then no-ops: in lfx
    we don't have a database backend by default, so there are no flows to list.
    """
    if not user_id:
        msg = "Session is invalid"
        raise ValueError(msg)
    if not flow_id:
        msg = "Flow ID is required"
        raise ValueError(msg)

    caller = "list_a2a_agents_by_flow_folder" if a2a_only else "list_flows_by_flow_folder"
    msg = f"{caller} called but lfx doesn't have database backend by default"
    logger.warning(msg)
    return []


async def list_a2a_agents_by_flow_folder(
    *,
    user_id: str | None = None,
    flow_id: str | None = None,
    order_params: dict | None = {"column": "updated_at", "direction": "desc"},  # noqa: B006, ARG001
) -> list[Data]:
    """Stub: lfx has no database backend, so there are no A2A agents to list.

    The real implementation lives in ``langflow.helpers.flow`` and filters flows on
    ``a2a_enabled``. See :func:`list_flows_by_flow_folder` for the same lfx/langflow split.
    """
    return await _list_flows_in_flow_folder(user_id=user_id, flow_id=flow_id, a2a_only=True)


async def list_flows_by_folder_id(
    *,
    user_id: str | None = None,
    folder_id: str | None = None,
) -> list[Data]:
    """Lists flows for the given user and in the same folder as the specified folder.

    Retrieves all flows belonging to the user identified by user_id
    that belong to the same folder as the folder identified by folder_id
    if the folder belongs to the user.

    In lfx, this is a stub that returns an empty list since we don't have
    a database backend by default.

    Args:
        user_id (str | None, optional): The user ID to list flows for. Defaults to None.
        folder_id (str | None, optional): The folder ID to list flows in the same folder as. Defaults to None.

    Returns:
        list[Data]: List of flows in the same folder as the folder identified by folder_id.

    Raises:
        ValueError: If user_id is not provided.
        ValueError: If Folder ID is not provided.
    """
    if not user_id:
        msg = "Session is invalid"
        raise ValueError(msg)
    if not folder_id:
        msg = "Folder ID is required"
        raise ValueError(msg)

    # In lfx, we don't have a database backend by default
    # This is a stub implementation
    logger.warning("list_flows_by_folder_id called but lfx doesn't have database backend by default")
    return []


async def get_flow_by_id_or_name(
    user_id: str,
    flow_id: str | None = None,
    flow_name: str | None = None,
) -> Data | None:
    """Get a flow by ID or name.

    Retrieves a flow by ID or name. If both are provided, flow_id is used.

    In lfx, this is a stub that returns None since we don't have
    a database backend by default.

    Args:
        user_id (str): The user ID to get the flow for.
        flow_id (str | None, optional): The flow ID. Defaults to None.
        flow_name (str | None, optional): The flow name. Defaults to None.

    Returns:
        Data | None: The flow data or None if not found.
    """
    if not user_id:
        msg = "Session is invalid"
        raise ValueError(msg)
    if not (flow_id or flow_name):
        msg = "Flow ID or Flow Name is required"
        raise ValueError(msg)

    # In lfx, we don't have a database backend by default
    # This is a stub implementation
    logger.warning("get_flow_by_id_or_name called but lfx doesn't have database backend by default")
    return None


async def load_flow(
    user_id: str,  # noqa: ARG001
    flow_id: str | None = None,
    flow_name: str | None = None,
    tweaks: dict | None = None,  # noqa: ARG001
) -> Graph:
    """Load a flow by ID or name.

    In lfx, this is a stub that raises an error since we don't have
    a database backend by default.

    Args:
        user_id: The user ID.
        flow_id: The flow ID to load.
        flow_name: The flow name to load.
        tweaks: Optional tweaks to apply to the flow.

    Returns:
        The loaded flow graph.
    """
    if not flow_id and not flow_name:
        msg = "Flow ID or Flow Name is required"
        raise ValueError(msg)

    # In lfx, we don't have a database backend by default
    # This is a stub implementation
    msg = f"load_flow not implemented in lfx - cannot load flow {flow_id or flow_name}"
    raise NotImplementedError(msg)


async def run_flow(
    inputs: dict | list[dict] | None = None,
    tweaks: dict | None = None,  # noqa: ARG001
    flow_id: str | None = None,  # noqa: ARG001
    flow_name: str | None = None,  # noqa: ARG001
    output_type: str | None = "chat",
    user_id: str | None = None,
    run_id: str | None = None,
    session_id: str | None = None,
    graph: Graph | None = None,
    execution_principal: ExecutionPrincipal | None = None,
    request_variables: Mapping[str, str] | None = None,  # noqa: ARG001
    *,
    end_user_id: str | None = None,
    persist_messages: bool | None = None,
) -> list[RunOutputs]:
    """Run a flow with given inputs.

    Args:
        inputs: Input values for the flow.
        tweaks: Optional tweaks to apply.
        flow_id: The flow ID to run.
        flow_name: The flow name to run.
        output_type: The type of output to return.
        user_id: The user ID.
        run_id: Optional run ID.
        session_id: Optional session ID.
        graph: Optional pre-loaded graph.
        execution_principal: Identity the child graph resolves connections under.
            A sub-flow inherits its parent's principal; without it the child would
            carry ``ExecutionPrincipal.unknown()`` and deny every connection.
        request_variables: The calling run's request variables. Ignored here: a
            child may read them only when the caller owns it, and without a flow
            store lfx cannot tell who owns the graph it was handed.
        end_user_id: The calling run's end user. Inherited by the nested run
            when passed; ``None`` leaves the target's own.
        persist_messages: The calling run's message-storage setting. Inherited
            by the nested run when passed; ``None`` leaves the target's own.

    Returns:
        List of run outputs.
    """
    if user_id is None:
        msg = "Session is invalid"
        raise ValueError(msg)

    if graph is None:
        # In lfx, we can't load flows from database
        msg = "run_flow requires a graph parameter in lfx"
        raise ValueError(msg)

    if run_id:
        graph.set_run_id(UUID(run_id))
    if session_id:
        graph.session_id = session_id
    if user_id:
        graph.user_id = user_id
    if execution_principal is not None:
        graph.execution_principal = execution_principal
    if end_user_id is not None:
        graph.end_user_id = end_user_id
    if persist_messages is not None:
        graph.persist_messages = persist_messages

    if inputs is None:
        inputs = []
    if isinstance(inputs, dict):
        inputs = [inputs]

    inputs_list = []
    inputs_components = []
    types = []

    for input_dict in inputs:
        inputs_list.append({INPUT_FIELD_NAME: input_dict.get("input_value", "")})
        inputs_components.append(input_dict.get("components", []))
        types.append(input_dict.get("type", "chat"))

    outputs = [
        vertex.id
        for vertex in graph.vertices
        if output_type == "debug"
        or (vertex.is_output and (output_type == "any" or (output_type and output_type in str(vertex.id).lower())))
    ]

    # In lfx, we don't have settings service, so use False as default
    fallback_to_env_vars = False

    from lfx.run.hitl import raise_if_nested_hitl_unsupported

    # A nested run cannot pause: a Human Input in here would silently not pause. Fail loud instead.
    raise_if_nested_hitl_unsupported(graph)

    return await graph.arun(
        inputs_list,
        outputs=outputs,
        inputs_components=inputs_components,
        types=types,
        fallback_to_env_vars=fallback_to_env_vars,
    )
