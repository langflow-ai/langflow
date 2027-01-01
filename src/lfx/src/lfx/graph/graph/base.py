from __future__ import annotations

import asyncio
import contextlib
import contextvars
import copy
import json
import queue
import sys
import threading
import traceback
import uuid
from collections import defaultdict, deque
from datetime import datetime, timezone
from functools import partial
from itertools import chain
from typing import TYPE_CHECKING, Any, cast

from ag_ui.core import RunFinishedEvent, RunStartedEvent

from lfx.exceptions.component import ComponentBuildError
from lfx.graph.edge.base import CycleEdge, Edge
from lfx.graph.exceptions import GraphPausedException
from lfx.graph.graph.constants import Finish, lazy_load_vertex_dict
from lfx.graph.graph.cycle_control import IF_ELSE_TYPE, check_cycles_are_controlled
from lfx.graph.graph.runnable_vertices_manager import RunnableVerticesManager
from lfx.graph.graph.schema import GraphData, GraphDump, StartConfigDict, VertexBuildResult
from lfx.graph.graph.state_model import create_state_model_from_graph
from lfx.graph.graph.unbuilt_terminals import never_built_message, never_built_terminal_ids
from lfx.graph.graph.utils import (
    find_all_cycle_edges,
    find_cycle_vertices,
    find_start_component_id,
    get_sorted_vertices,
    process_flow,
    should_continue,
)
from lfx.graph.schema import InterfaceComponentTypes, RunOutputs
from lfx.graph.utils import log_vertex_build
from lfx.graph.vertex.base import Vertex, VertexStates
from lfx.graph.vertex.schema import NodeData, NodeTypeEnum
from lfx.graph.vertex.vertex_types import ComponentVertex, InterfaceVertex, StateVertex
from lfx.log.logger import LogConfig, configure, logger
from lfx.observability import (
    APPLICATION_TRACER_NAME,
    _root_error_type,
    get_execution_client,
    get_execution_protocol,
    get_queued_trace_link,
)
from lfx.schema.dotdict import dotdict
from lfx.schema.schema import INPUT_FIELD_NAME, InputType, OutputValue
from lfx.services.authorization.base import ExecutionPrincipal
from lfx.services.cache.utils import CacheMiss
from lfx.services.deps import get_chat_service, get_tracing_service
from lfx.utils.async_helpers import run_until_complete
from lfx.utils.flow_code import normalize_code_for_import

try:
    from opentelemetry import trace as otel_trace
    from opentelemetry.context import Context as OtelContext
except ImportError:
    # lfx does not depend on opentelemetry directly, though opentelemetry-api can still be
    # installed without opentelemetry-sdk (e.g., via FastAPI >= 0.142). So otel_trace is not None
    # does not imply tracing is configured; see _has_configured_tracer_provider().
    otel_trace = None
    OtelContext = None

FLOW_EXECUTION_SPAN_NAME = "flow.execute"

# Routers that record what they skip for the whole run, so a list input can tell which sources to leave out.
_RECORDING_ROUTER_TYPES = frozenset({IF_ELSE_TYPE, "SmartRouter"})


def _has_configured_tracer_provider() -> bool:
    """Return True when a real OpenTelemetry TracerProvider has been installed.

    ``opentelemetry-api`` may be installed without ``opentelemetry-sdk`` (FastAPI >= 0.142
    pulls in the API package), leaving the default ``ProxyTracerProvider`` in place where
    every span is non-recording even after the caller opens ``flow_execution_span()``.
    """
    if otel_trace is None:
        return False
    provider = otel_trace.get_tracer_provider()
    return not isinstance(provider, (otel_trace.ProxyTracerProvider, otel_trace.NoOpTracerProvider))


class FlowSpanScope:
    """Lets a driver that handles its own component errors still mark the run as failed.

    The /build vertex walk catches a component exception, turns it into an error output for the
    client and stops walking, rather than re-raising. The span's own except clauses therefore
    never see it, and without this the run would be exported as a success. Callers that let
    exceptions propagate (arun, async_start, process) need none of this and ignore the scope.

    Only the exception *type* is accepted, never the message: component output ends up in those
    messages and must not reach the operator's APM.
    """

    __slots__ = ("error_type",)

    def __init__(self) -> None:
        self.error_type: str | None = None

    def record_error(self, error_type: str) -> None:
        self.error_type = error_type


INPUT_TYPE_COMPONENT_TYPES = {
    "chat": {InterfaceComponentTypes.ChatInput.value},
    "text": {InterfaceComponentTypes.TextInput.value},
}

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Generator, Iterable
    from typing import Any

    from opentelemetry.trace import Span

    from lfx.custom.custom_component.component import Component
    from lfx.events.event_manager import EventManager
    from lfx.graph.checkpoint.schema import GraphCheckpoint
    from lfx.graph.checkpoint.store import CheckpointStore
    from lfx.graph.edge.schema import EdgeData
    from lfx.graph.schema import ResultData
    from lfx.graph.supervisor import RunSupervisor
    from lfx.schema.schema import InputValueRequest
    from lfx.services.chat.schema import GetCache, SetCache
    from lfx.services.tracing.service import TracingService


def _serving_trace_end_user_enabled() -> bool:
    """Whether the operator opted into forwarding the end-user id to the tracing provider (I4).

    Default False (fail-closed): the end-user id is PII and tracing providers are third-party. Reads
    the serving setting lazily; any resolution failure (lfx-standalone / no settings) is treated as
    off so telemetry never leaks the identity by accident.
    """
    try:
        from lfx.services.deps import get_settings_service

        settings_service = get_settings_service()
    except (ImportError, AttributeError, RuntimeError):
        return False
    if settings_service is None:
        return False
    return bool(getattr(settings_service.settings, "serving_trace_end_user", False))


class Graph:
    """A class representing a graph of vertices and edges."""

    def __init__(
        self,
        start: Component | None = None,
        end: Component | None = None,
        flow_id: str | None = None,
        flow_name: str | None = None,
        description: str | None = None,
        user_id: str | None = None,
        log_config: LogConfig | None = None,
        context: dict[str, Any] | None = None,
        *,
        instantiate_components: bool = True,
        snapshot_history_limit: int | None = None,
        authorized_legacy_flow_ids: set[str] | frozenset[str] | None = None,
        authorized_extra_file_scopes: set[str] | frozenset[str] | None = None,
    ) -> None:
        """Initializes a new Graph instance.

        If both start and end components are provided, the graph is initialized and prepared for execution.
        If only one is provided, a ValueError is raised. The context must be a dictionary if specified,
        otherwise a TypeError is raised. Internal data structures for vertices, edges, state management,
        run management, and tracing are set up during initialization.
        """
        self._snapshot_history_limit = self._validate_snapshot_history_limit(snapshot_history_limit)
        if log_config:
            configure(**log_config)

        self._start = start
        self._state_model = None
        self._end = end
        self._prepared = False
        self._runs = 0
        self._updates = 0
        self.flow_id = flow_id
        # Server-set provenance for a public flow whose execution uses a virtual
        # flow_id. Request data must never populate this storage scope.
        self.source_flow_id: str | None = None
        # False for a shipped flow run under another flow's id: no stored copy holds its tool settings.
        self.runs_stored_flow = True
        self.authorized_legacy_flow_ids = frozenset(authorized_legacy_flow_ids or ())
        # Server-stamped extra storage scopes for THIS run's user (for example a deployer's folder a service
        # account may read). Never taken from request data; a run copy gets its own, never the template's.
        self.authorized_extra_file_scopes = frozenset(authorized_extra_file_scopes or ())
        self.flow_name = flow_name
        self.description = description
        self.user_id = user_id
        self.execution_principal = ExecutionPrincipal.unknown()
        # Runtime provenance, never read from flow JSON or caller-supplied IDs.
        # Standalone LFX's synthetic identity must not select a new file tree each run.
        self._headless_filesystem_user_id: str | None = None
        # Warm-registry templates need the parsed graph structure without
        # executing component constructors at preload/reconcile time. Normal
        # graphs keep the historical eager-instantiation behavior.
        self._instantiate_components_on_initialize = instantiate_components
        # Warm parsing cannot emit migration/error events into an authenticated
        # user's keyspace. Such templates stay cold-only so request parsing can
        # preserve the historical per-user extension-event contract.
        self.requires_extension_event_replay = False
        # Optional caller-supplied label forwarded to tracing providers. Kept
        # distinct from ``self.user_id`` so request-supplied identifiers can be
        # surfaced in external traces (e.g. Langfuse trace metadata) without
        # leaking into authn/authz paths.
        self.tracing_user_id: str | None = None
        # Serving-plane end-user id (the gateway-injected identity for this run).
        # In-memory only, never persisted: the single carrier every service reads to
        # scope memory (and, later, telemetry and agent file writes) to the end user
        # while execution still runs as ``self.user_id`` (the service account). ``None``
        # on the editor plane and for anonymous/feature-off runs, so those paths are
        # byte-for-byte unchanged.
        self.end_user_id: str | None = None
        self._is_input_vertices: list[str] = []
        self._is_output_vertices: list[str] = []
        self._is_state_vertices: list[str] | None = None
        self.has_session_id_vertices: list[str] = []
        self._sorted_vertices_layers: list[list[str]] = []
        self._run_id = ""
        self._session_id = ""
        # Whether components in this run may persist chat memory. Set False for
        # anonymous serving-plane runs (ephemeral); bound per component execution
        # in get_instance_results so astore_message can skip the DB write.
        self.persist_messages: bool = True
        # The caller's error policy, set by the API per run: True for the flow's owner,
        # False for any other caller, who must not get raw component errors or server
        # tracebacks. None when nothing sets it, as in lfx serve.
        self.expose_error_details: bool | None = None
        self._start_time = datetime.now(timezone.utc)
        self.inactivated_vertices: set = set()
        # Branch stops are transient and must be released by the vertex that
        # created them. The graph can execute sibling vertices concurrently, so
        # a graph-wide reset when one sibling finishes would otherwise revive a
        # branch stopped by another sibling that is still running.
        self.branch_inactivation_sources: dict[str, set[str]] = {}
        self.activated_vertices: list[str] = []
        self.vertices_layers: list[list[str]] = []
        self.vertices_to_run: set[str] = set()
        self.stop_vertex: str | None = None
        self.inactive_vertices: set = set()
        # Conditional routing system (separate from ACTIVE/INACTIVE cycle management)
        self.conditionally_excluded_vertices: set = set()  # Vertices excluded by conditional routing
        self.conditional_exclusion_sources: dict[str, set[str]] = {}  # Maps source vertex -> excluded vertices
        self.conditional_exclusion_outputs: dict[str, set[str]] = {}  # Maps source vertex -> excluded outputs
        self.edges: list[CycleEdge] = []
        self.vertices: list[Vertex] = []
        self.run_manager = RunnableVerticesManager()
        self._vertices: list[NodeData] = []
        self._edges: list[EdgeData] = []

        self.top_level_vertices: list[str] = []
        self.vertex_map: dict[str, Vertex] = {}
        self.predecessor_map: dict[str, list[str]] = defaultdict(list)
        self.successor_map: dict[str, list[str]] = defaultdict(list)
        self.in_degree_map: dict[str, int] = defaultdict(int)
        self.parent_child_map: dict[str, list[str]] = defaultdict(list)
        self._run_queue: deque[str] = deque()
        self._first_layer: list[str] = []
        self._lock: asyncio.Lock | None = None
        self.raw_graph_data: GraphData = {"nodes": [], "edges": []}
        self._is_cyclic: bool | None = None
        self._cycles: list[tuple[str, str]] | None = None
        self._cycle_vertices: set[str] | None = None
        # Every vertex a branch stop made inactive this run; a stop releases its hold on completion.
        self.branch_skipped_vertices: set[str] = set()
        # Vertices a router's skip left running, to schedule when that router completes. None of the
        # vertices it skipped will complete to do it.
        self._kept_after_skip: dict[str, set[str]] = defaultdict(set)
        self._call_order: list[str] = []
        self._snapshots: list[dict[str, Any]] = []
        self._end_trace_tasks: set[asyncio.Task] = set()
        # The open flow.execute span, while one is open. See flow_execution_span.
        self._flow_span: Span | None = None
        self._is_subgraph = False
        self.checkpointing_enabled = False
        self.pause_requested = False
        self.pause_info: dict[str, Any] | None = None
        self.checkpoint_store: CheckpointStore | None = None
        self.job_id: str | None = None
        self.resumed_from_checkpoint = False
        # Vertices already built at checkpoint time: on resume their async generators are exhausted,
        # so the output-collection loop must NOT re-consume them. Empty for fresh (non-resume) runs.
        self.checkpoint_restored_built_ids: set[str] = set()
        # Built vertices whose live output (Tool/model client) was opaque-dropped to None in the
        # checkpoint: only these re-run on resume to regenerate the object, so producers whose output
        # round-tripped (e.g. an Agent's Message) are not needlessly re-executed. Empty otherwise.
        self.checkpoint_opaque_dropped_ids: set[str] = set()
        self.pause_probe: Callable[[str], Any] | None = None
        # Set by a caller, or created from settings on the first build. None after that means off.
        self.supervisor: RunSupervisor | None = None
        self._supervisor_resolved = False

        if context and not isinstance(context, dict):
            msg = "Context must be a dictionary"
            raise TypeError(msg)
        self._context = dotdict(context or {})
        # Lazy initialization - only get tracing service when needed
        self._tracing_service: TracingService | None = None
        self._tracing_service_initialized = False
        if start is not None and end is not None:
            self._set_start_and_end(start, end)
            self.prepare(start_component_id=start.get_id())
        if (start is not None and end is None) or (start is None and end is not None):
            msg = "You must provide both input and output components"
            raise ValueError(msg)

    @property
    def lock(self):
        """Lazy initialization of asyncio.Lock to avoid event loop binding issues."""
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    @property
    def context(self) -> dotdict:
        if isinstance(self._context, dotdict):
            return self._context
        return dotdict(self._context)

    @context.setter
    def context(self, value: dict[str, Any]):
        if not isinstance(value, dict):
            msg = "Context must be a dictionary"
            raise TypeError(msg)
        if isinstance(value, dict):
            value = dotdict(value)
        self._context = value

    @property
    def session_id(self):
        return self._session_id

    @session_id.setter
    def session_id(self, value: str):
        self._session_id = value

    @property
    def state_model(self):
        if not self._state_model:
            self._state_model = create_state_model_from_graph(self)
        return self._state_model

    def __add__(self, other):
        if not isinstance(other, Graph):
            msg = "Can only add Graph objects"
            raise TypeError(msg)
        # Add the vertices and edges from the other graph to this graph
        new_instance = copy.deepcopy(self)
        for vertex in other.vertices:
            # This updates the edges as well
            new_instance.add_vertex(vertex)
        new_instance.build_graph_maps(new_instance.edges)
        new_instance.define_vertices_lists()
        return new_instance

    def __iadd__(self, other):
        if not isinstance(other, Graph):
            msg = "Can only add Graph objects"
            raise TypeError(msg)
        # Add the vertices and edges from the other graph to this graph
        for vertex in other.vertices:
            # This updates the edges as well
            self.add_vertex(vertex)
        self.build_graph_maps(self.edges)
        self.define_vertices_lists()
        return self

    @property
    def tracing_service(self) -> TracingService | None:
        """Lazily initialize tracing service only when accessed."""
        if not self._tracing_service_initialized:
            try:
                self._tracing_service = get_tracing_service()
            except Exception:  # noqa: BLE001
                logger.exception("Error getting tracing service")
                self._tracing_service = None
            self._tracing_service_initialized = True
        return self._tracing_service

    def dumps(
        self,
        name: str | None = None,
        description: str | None = None,
        endpoint_name: str | None = None,
    ) -> str:
        graph_dict = self.dump(name, description, endpoint_name)
        return json.dumps(graph_dict, indent=4, sort_keys=True)

    def dump(
        self, name: str | None = None, description: str | None = None, endpoint_name: str | None = None
    ) -> GraphDump:
        if self.raw_graph_data != {"nodes": [], "edges": []}:
            data_dict = self.raw_graph_data
        else:
            # we need to convert the vertices and edges to json
            nodes = [node.to_data() for node in self.vertices]
            edges = [edge.to_data() for edge in self.edges]
            self.raw_graph_data = {"nodes": nodes, "edges": edges}
            data_dict = self.raw_graph_data
        graph_dict: GraphDump = {
            "data": data_dict,
            "is_component": len(data_dict.get("nodes", [])) == 1 and data_dict["edges"] == [],
        }
        if name:
            graph_dict["name"] = name
        elif name is None and self.flow_name:
            graph_dict["name"] = self.flow_name
        if description:
            graph_dict["description"] = description
        elif description is None and self.description:
            graph_dict["description"] = self.description
        if endpoint_name is not None:
            graph_dict["endpoint_name"] = str(endpoint_name)
        return graph_dict

    def add_nodes_and_edges(self, nodes: list[NodeData], edges: list[EdgeData]) -> None:
        self._vertices = nodes
        self._edges = edges
        self.raw_graph_data = {"nodes": nodes, "edges": edges}
        self.top_level_vertices = []
        for vertex in self._vertices:
            if vertex_id := vertex.get("id"):
                self.top_level_vertices.append(vertex_id)

        self._cycle_vertices = None
        self._is_cyclic = None
        self._graph_data = process_flow(self.raw_graph_data)

        # Group proxies may replace child template fields while process_flow expands the graph.
        # Re-check the effective anonymous graph before initialize instantiates those children.
        from lfx.services.authorization import PUBLIC_ANONYMOUS_ACTOR_ID

        if str(self.user_id) == str(PUBLIC_ANONYMOUS_ACTOR_ID):
            from lfx.utils.flow_validation import revalidate_public_executable_flow

            revalidate_public_executable_flow(self._graph_data)

        # Group proxies can replace a child's type-specific input or code after the payload
        # checks in from_payload. Apply the active restricted policies to the executable view
        # before initialize constructs any child component.
        from lfx.services.deps import get_settings_service

        settings_service = get_settings_service()
        if settings_service is not None and (
            not getattr(settings_service.settings, "allow_custom_components", True)
            or getattr(settings_service.settings, "block_code_interpreter_components", False)
        ):
            from lfx.utils.flow_validation import validate_flow_for_current_settings

            validate_flow_for_current_settings(self._graph_data)

        self._vertices = self._graph_data["nodes"]
        self._edges = self._graph_data["edges"]
        self._cycle_vertices = None
        self._is_cyclic = None
        self.run_manager.cycle_vertices.clear()
        self.initialize()

    def add_component(self, component: Component, component_id: str | None = None) -> str:
        component_id = component_id or component.get_id()
        if component_id in self.vertex_map:
            return component_id
        component.set_id(component_id)
        if component_id in self.vertex_map:
            msg = f"Component ID {component_id} already exists"
            raise ValueError(msg)
        frontend_node = component.to_frontend_node()
        self._vertices.append(frontend_node)
        vertex = self._create_vertex(frontend_node)
        vertex.add_component_instance(component)
        self._add_vertex(vertex)
        if component.get_edges():
            for edge in component.get_edges():
                self._add_edge(edge)

        if component.get_components():
            for _component in component.get_components():
                self.add_component(_component)

        return component_id

    def _set_start_and_end(self, start: Component, end: Component) -> None:
        if not hasattr(start, "to_frontend_node"):
            msg = f"start must be a Component. Got {type(start)}"
            raise TypeError(msg)
        if not hasattr(end, "to_frontend_node"):
            msg = f"end must be a Component. Got {type(end)}"
            raise TypeError(msg)
        self.add_component(start, start.get_id())
        self.add_component(end, end.get_id())

    def add_component_edge(self, source_id: str, output_input_tuple: tuple[str, str], target_id: str) -> None:
        source_vertex = self.get_vertex(source_id)
        if not isinstance(source_vertex, ComponentVertex):
            msg = f"Source vertex {source_id} is not a component vertex."
            raise TypeError(msg)
        target_vertex = self.get_vertex(target_id)
        if not isinstance(target_vertex, ComponentVertex):
            msg = f"Target vertex {target_id} is not a component vertex."
            raise TypeError(msg)
        output_name, input_name = output_input_tuple
        if source_vertex.custom_component is None:
            msg = f"Source vertex {source_id} does not have a custom component."
            raise ValueError(msg)
        if target_vertex.custom_component is None:
            msg = f"Target vertex {target_id} does not have a custom component."
            raise ValueError(msg)

        try:
            input_field = target_vertex.get_input(input_name)
            input_types = input_field.input_types
            input_field_type = str(input_field.field_type)
        except ValueError as e:
            input_field = target_vertex.data.get("node", {}).get("template", {}).get(input_name)
            if not input_field:
                msg = f"Input field {input_name} not found in target vertex {target_id}"
                raise ValueError(msg) from e
            input_types = input_field.get("input_types", [])
            input_field_type = input_field.get("type", "")

        edge_data: EdgeData = {
            "source": source_id,
            "target": target_id,
            "data": {
                "sourceHandle": {
                    "dataType": source_vertex.custom_component.name
                    or source_vertex.custom_component.__class__.__name__,
                    "id": source_vertex.id,
                    "name": output_name,
                    "output_types": source_vertex.get_output(output_name).types,
                },
                "targetHandle": {
                    "fieldName": input_name,
                    "id": target_vertex.id,
                    "inputTypes": input_types,
                    "type": input_field_type,
                },
            },
        }
        self._add_edge(edge_data)

    @contextlib.contextmanager
    def _flow_span_scope(self, *, open_flow_span: bool):
        """Open the flow span for a run, or defer to the caller that already opened one.

        The guard is here because deferring and then not opening one is the failure this flag
        makes possible, and it is silent: the run simply produces no flow span. Warn rather than
        raise, because telemetry must never take a run down.
        """
        if open_flow_span:
            with self.flow_execution_span(make_current=False):
                yield
            return
        if (
            otel_trace is not None
            and not self._is_subgraph
            and _has_configured_tracer_provider()
            # A sampled-out span still has a valid context.
            and not otel_trace.get_current_span().get_span_context().is_valid
        ):
            logger.warning(
                "async_start was told the caller owns the flow span, but no span is current, "
                "so this run will not be recorded. The caller should open "
                "graph.flow_execution_span() around its consumption of the stream."
            )
        yield

    async def async_start(
        self,
        inputs: list[dict] | None = None,
        max_iterations: int | None = None,
        config: StartConfigDict | None = None,
        event_manager: EventManager | None = None,
        *,
        user_id: str | None = None,
        reset_output_values: bool = True,
        fallback_to_env_vars: bool = False,
        open_flow_span: bool = True,
    ):
        """Run the graph, yielding each step.

        Pass the authenticated caller as ``user_id``. It is forwarded to each
        vertex build and is never inferred from cached graph state.

        open_flow_span=False says the caller already opened the flow span and this run belongs
        to it. Prefer that: a span opened here cannot be made current, because this is an async
        generator and the context token would be attached and detached across its suspension
        points, so nothing that runs inside the graph nests under the flow span. A caller that
        is a coroutine has no such problem, so the span it opens is a real parent.

        Left defaulting to True so a caller that has not been converted still gets a span rather
        than silently none. Those runs keep the flat shape.
        """
        with self._flow_span_scope(open_flow_span=open_flow_span):
            # Preserve start_component_id from constructor if available
            start_component_id = self._start.get_id() if self._start else None
            self.prepare(start_component_id=start_component_id)
            if reset_output_values:
                self._reset_all_output_values()

            await self.initialize_run()

            # The idea is for this to return a generator that yields the result of
            # each step call and raise StopIteration when the graph is done
            if config is not None:
                self.__apply_config(config)
            # I want to keep a counter of how many tyimes result.vertex.id
            # has been yielded
            yielded_counts: dict[str, int] = defaultdict(int)

            while should_continue(yielded_counts, max_iterations):
                result = await self.astep(
                    event_manager=event_manager,
                    inputs=inputs,
                    user_id=user_id,
                    fallback_to_env_vars=fallback_to_env_vars,
                )
                yield result
                if isinstance(result, Finish):
                    return
                if hasattr(result, "vertex"):
                    yielded_counts[result.vertex.id] += 1
                    # Emit on_end_vertex event for each completed vertex
                    if event_manager is not None:
                        result_data_dict = None
                        if hasattr(result, "result_dict") and result.result_dict:
                            try:
                                result_data_dict = result.result_dict.model_dump()
                            except (AttributeError, TypeError):
                                result_data_dict = result.result_dict
                        build_data = {
                            "id": result.vertex.id,
                            "valid": result.valid if hasattr(result, "valid") else True,
                            "data": result_data_dict,
                        }
                        event_manager.on_end_vertex(data={"build_data": build_data})

            msg = "Max iterations reached"
            raise ValueError(msg)

    def _snapshot(self):
        return {
            "_run_queue": self._run_queue.copy(),
            "_first_layer": self._first_layer.copy(),
            "vertices_layers": copy.deepcopy(self.vertices_layers),
            "vertices_to_run": copy.deepcopy(self.vertices_to_run),
            "run_manager": copy.deepcopy(self.run_manager.to_dict()),
        }

    def __apply_config(self, config: StartConfigDict) -> None:
        for vertex in self.vertices:
            if vertex.custom_component is None:
                continue
            for output in vertex.custom_component.get_outputs_map().values():
                for key, value in config["output"].items():
                    setattr(output, key, value)

    def _reset_all_output_values(self) -> None:
        for vertex in self.vertices:
            if vertex.custom_component is None:
                continue
            vertex.custom_component.reset_all_output_values()

    def start(
        self,
        inputs: list[dict] | None = None,
        max_iterations: int | None = None,
        config: StartConfigDict | None = None,
        event_manager: EventManager | None = None,
    ) -> Generator:
        """Starts the graph execution synchronously by creating a new event loop in a separate thread.

        Args:
            inputs: Optional list of input dictionaries
            max_iterations: Optional maximum number of iterations
            config: Optional configuration dictionary
            event_manager: Optional event manager

        Returns:
            Generator yielding results from graph execution
        """
        if self.is_cyclic and max_iterations is None:
            msg = "You must specify a max_iterations if the graph is cyclic"
            raise ValueError(msg)

        if config is not None:
            self.__apply_config(config)

        # Create a queue for passing results and errors between threads
        result_queue: queue.Queue[VertexBuildResult | Exception | None] = queue.Queue()

        # Function to run async code in separate thread
        def run_async_code():
            # Create new event loop for this thread
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

            try:
                # Nothing is caught inside this block on purpose. A failure has to leave the
                # span scope for the span to see it: caught in here, the context manager exits
                # cleanly and a failed run is exported as status "ok", which is worse than no
                # telemetry because it looks like a healthy run.
                #
                # A thread entry point rather than a generator, so the span can be current for
                # every anext below. See async_start.
                try:
                    with self.flow_execution_span():
                        # By keyword: async_start takes (inputs, max_iterations, config,
                        # event_manager), so positionally the event manager lands in config and
                        # __apply_config subscripts it. config is already applied above, so it
                        # is deliberately not forwarded again.
                        async_gen = self.async_start(
                            inputs=inputs,
                            max_iterations=max_iterations,
                            event_manager=event_manager,
                            open_flow_span=False,
                        )

                        while True:
                            try:
                                result = loop.run_until_complete(anext(async_gen))
                                result_queue.put(result)

                                if isinstance(result, Finish):
                                    break

                            except StopAsyncIteration:
                                break
                except Exception as exc:  # noqa: BLE001 - the worker boundary; see below
                    # Every Exception, not just ValueError. This runs on a thread, so anything
                    # not put on the queue dies with the thread while the caller reads the None
                    # below and sees a clean end of stream. The generator consumer re-raises
                    # whatever arrives here, so the caller gets the failure it would have got
                    # from a synchronous call.
                    result_queue.put(exc)
            finally:
                # Ensure all pending tasks are completed
                pending = asyncio.all_tasks(loop)
                if pending:
                    # Create a future to gather all pending tasks
                    cleanup_future = asyncio.gather(*pending, return_exceptions=True)
                    loop.run_until_complete(cleanup_future)

                # Close the loop
                loop.close()
                # Signal completion, after any exception above so the caller reads that first.
                result_queue.put(None)

        # Start thread for async execution, carrying the caller's context into it.
        #
        # A new thread starts with an empty context, so without this the flow span opened inside
        # run_async_code finds no current span and starts a brand-new trace: measured, the
        # caller's span and flow.execute came back with different trace ids and no parent or
        # link between them, which is exactly the correlation this PR exists to provide. The
        # same copy carries the protocol and client contextvars, which are set at the entry
        # point for the same reason.
        #
        # The caller's span is still recording while the generator below is consumed, so the
        # flow span parents to it normally. A caller that abandons the generator early leaves a
        # dead parent, which flow_execution_span already handles by linking instead.
        context = contextvars.copy_context()
        thread = threading.Thread(target=context.run, args=(run_async_code,))
        thread.start()

        # Yield results from queue
        while True:
            result = result_queue.get()
            if result is None:
                break
            if isinstance(result, Exception):
                raise result
            yield result

        # Wait for thread to complete
        thread.join()

    def _add_edge(self, edge: EdgeData) -> None:
        self.add_edge(edge)
        source_id = edge["data"]["sourceHandle"]["id"]
        target_id = edge["data"]["targetHandle"]["id"]
        self.predecessor_map[target_id].append(source_id)
        self.successor_map[source_id].append(target_id)
        self.in_degree_map[target_id] += 1
        self.parent_child_map[source_id].append(target_id)

    def add_node(self, node: NodeData) -> None:
        self._vertices.append(node)

    def add_edge(self, edge: EdgeData) -> None:
        # Check if the edge already exists
        if edge in self._edges:
            return
        self._edges.append(edge)

    def initialize(self) -> None:
        self._build_graph()
        self.build_graph_maps(self.edges)
        self.define_vertices_lists()

    @property
    def is_state_vertices(self) -> list[str]:
        """Returns a cached list of vertex IDs for vertices marked as state vertices.

        The list is computed on first access by filtering vertices with `is_state` set to True and is
        cached for future calls.
        """
        if self._is_state_vertices is None:
            self._is_state_vertices = [vertex.id for vertex in self.vertices if vertex.is_state]
        return self._is_state_vertices

    def activate_state_vertices(self, name: str, caller: str) -> None:
        """Activates vertices associated with a given state name.

        Marks vertices with the specified state name, as well as their successors and related
        predecessors. The state manager is then updated with the new state record.
        """
        vertices_ids = set()
        new_predecessor_map = {}
        activated_vertices = []
        for vertex_id in self.is_state_vertices:
            caller_vertex = self.get_vertex(caller)
            vertex = self.get_vertex(vertex_id)
            if vertex_id == caller or vertex.display_name == caller_vertex.display_name:
                continue
            ctx_key = vertex.raw_params.get("context_key")
            if isinstance(ctx_key, str) and name in ctx_key and vertex_id != caller and isinstance(vertex, StateVertex):
                activated_vertices.append(vertex_id)
                vertices_ids.add(vertex_id)
                successors = self.get_all_successors(vertex, flat=True)
                # Update run_manager.run_predecessors because we are activating vertices
                # The run_prdecessors is the predecessor map of the vertices
                # we remove the vertex_id from the predecessor map whenever we run a vertex
                # So we need to get all edges of the vertex and successors
                # and run self.build_adjacency_maps(edges) to get the new predecessor map
                # that is not complete but we can use to update the run_predecessors
                successors_predecessors = set()
                for sucessor in successors:
                    successors_predecessors.update(self.get_all_predecessors(sucessor))

                edges_set = set()
                for _vertex in [vertex, *successors, *successors_predecessors]:
                    edges_set.update(_vertex.edges)
                    if _vertex.state == VertexStates.INACTIVE:
                        _vertex.set_state("ACTIVE")

                    vertices_ids.add(_vertex.id)
                edges = list(edges_set)
                predecessor_map, _ = self.build_adjacency_maps(edges)
                new_predecessor_map.update(predecessor_map)

        vertices_ids.update(new_predecessor_map.keys())
        vertices_ids.update(v_id for value_list in new_predecessor_map.values() for v_id in value_list)

        self.activated_vertices = activated_vertices
        self.vertices_to_run.update(vertices_ids)
        self.run_manager.update_run_state(
            run_predecessors=new_predecessor_map,
            vertices_to_run=self.vertices_to_run,
        )

    def reset_activated_vertices(self) -> None:
        """Resets the activated vertices in the graph."""
        self.activated_vertices = []

    def validate_stream(self) -> None:
        """Validates the stream configuration of the graph.

        If there are two vertices in the same graph (connected by edges)
        that have `stream=True` or `streaming=True`, raises a `ValueError`.

        Raises:
            ValueError: If two connected vertices have `stream=True` or `streaming=True`.
        """
        for vertex in self.vertices:
            if vertex.params.get("stream") or vertex.params.get("streaming"):
                successors = self.get_all_successors(vertex)
                for successor in successors:
                    if successor.params.get("stream") or successor.params.get("streaming"):
                        msg = (
                            f"Components {vertex.display_name} and {successor.display_name} "
                            "are connected and both have stream or streaming set to True"
                        )
                        raise ValueError(msg)

    @property
    def first_layer(self):
        if self._first_layer is None:
            msg = "Graph not prepared. Call prepare() first."
            raise ValueError(msg)
        return self._first_layer

    @property
    def is_cyclic(self):
        """Check if the graph has any cycles.

        Returns:
            bool: True if the graph has any cycles, False otherwise.
        """
        if self._is_cyclic is None:
            self._is_cyclic = bool(self.cycle_vertices)
        return self._is_cyclic

    @property
    def run_id(self):
        """The ID of the current run.

        Returns:
            str: The run ID.

        Raises:
            ValueError: If the run ID is not set.
        """
        if not self._run_id:
            msg = "Run ID not set"
            raise ValueError(msg)
        return self._run_id

    def set_run_id(self, run_id: uuid.UUID | str | None = None) -> None:
        """Sets the ID of the current run.

        Args:
            run_id (str): The run ID.
        """
        if run_id is None:
            run_id = uuid.uuid4()

        self._run_id = str(run_id)

    def request_pause(self, reason: str = "pause_requested", data: dict[str, Any] | None = None) -> None:
        if self._is_subgraph:
            # A Loop runs each row in an isolated graph without a resumable checkpoint.
            msg = "A Loop iteration cannot pause for a human decision. Move the approval outside the Loop."
            raise ValueError(msg)
        if reason == "human_input_required" and not self.checkpointing_enabled:
            msg = "This run cannot pause for Human Input. Use a run mode that supports human decisions."
            raise ValueError(msg)
        self.pause_requested = True
        self.pause_info = {"reason": reason, "data": data or {}}

    @classmethod
    def resume_from_checkpoint(
        cls,
        checkpoint: GraphCheckpoint,
        *,
        checkpoint_store: CheckpointStore | None = None,
        snapshot_history_limit: int | None = None,
    ):
        from lfx.graph.checkpoint.resume import restore_graph_from_checkpoint

        return restore_graph_from_checkpoint(
            checkpoint, store=checkpoint_store, snapshot_history_limit=snapshot_history_limit
        )

    def resume_first_layer(self) -> list[str]:
        from lfx.graph.checkpoint.resume import compute_resume_layer

        return compute_resume_layer(self)

    def build_checkpoint(self) -> GraphCheckpoint:
        from lfx.graph.checkpoint.builder import build_checkpoint

        return build_checkpoint(self)

    def _persist_resolved_branch_exclusions(self) -> None:
        """Promote already-answered HumanInput decisions into the persistent exclusion channel.

        A HumanInput stops its non-chosen branches with ``self.stop()`` (transient INACTIVE: reset
        per build and never checkpointed). When a later HumanInput pauses, the earlier node's dead
        branches would revive on resume and run — surfacing extra outputs and a re-paused first node.
        Move each resolved decision into ``conditionally_excluded_vertices`` (the same durable channel
        ConditionalRouter uses) so the dead branches stay dead across the resume. Derived from graph
        edges plus the recorded decision, so it also covers saved flows whose frozen component code
        predates any in-component exclusion call.
        """
        decisions = getattr(self, "human_input_decisions", {}) or {}
        if not decisions:
            return
        for vertex in self.vertices:
            if (getattr(vertex, "data", None) or {}).get("type") != "HumanInput":
                continue
            decision = decisions.get(f"{vertex.id}:{self.run_id}")
            if not decision:
                continue
            chosen = decision.get("action_id")
            branch_outputs = {
                edge.source_handle.name
                for edge in self.edges
                if edge.source_id == vertex.id and edge.source_handle.name.startswith("branch_")
            }
            non_chosen = sorted(branch_outputs - {f"branch_{chosen}"})
            if non_chosen:
                self.exclude_branches_conditionally(vertex.id, non_chosen)

    async def _check_for_pause_signal(self) -> None:
        if self.pause_probe is None or self.job_id is None:
            return
        decision = await self.pause_probe(self.job_id)
        if decision == "pause":
            self.request_pause()
        elif decision == "cancel":
            raise asyncio.CancelledError

    async def check_and_handle_pause(self) -> None:
        """Boundary hook: consult the probe and suspend if a pause is pending.

        Raises GraphPausedException after persisting the checkpoint. Default-off:
        with no probe, no pause request, or checkpointing disabled this is a no-op,
        so existing flows are unchanged.
        """
        await self._check_for_pause_signal()
        if not (self.checkpointing_enabled and self.pause_requested):
            return
        self._persist_resolved_branch_exclusions()
        checkpoint = self.build_checkpoint()
        store = self.checkpoint_store
        if store is None:
            from lfx.services.deps import get_checkpoint_service

            store = get_checkpoint_service()
        await store.save(checkpoint)
        info = self.pause_info or {}
        raise GraphPausedException(
            checkpoint_id=checkpoint.checkpoint_id,
            reason=info.get("reason", "pause_requested"),
            data=info.get("data"),
        )

    async def initialize_run(self) -> None:
        if not self._run_id:
            self.set_run_id()
        # The parent run owns tracing for Loop iteration subgraphs.
        if self.tracing_service and not self._is_subgraph:
            # Serving-plane telemetry attribution: surface the end user as the SEPARATE tracing label
            # (never the primary trace user_id, which stays the SID). Gated OFF by default: the
            # end-user id is PII and tracing providers are third-party SaaS, so it is forwarded only
            # when the operator opts in via ``serving_trace_end_user``, matching the fail-closed
            # posture of outbound MCP forwarding. Only fills when an identified serving run set
            # end_user_id and no explicit caller label was already provided.
            if self.end_user_id and not self.tracing_user_id and _serving_trace_end_user_enabled():
                self.tracing_user_id = self.end_user_id
            run_name = f"{self.flow_name} - {self.flow_id}"
            await self.tracing_service.start_tracers(
                run_id=uuid.UUID(self._run_id),
                run_name=run_name,
                user_id=self.user_id,
                session_id=self.session_id,
                flow_id=self.flow_id,
                tracing_user_id=self.tracing_user_id,
            )

    @contextlib.contextmanager
    def flow_execution_span(self, *, make_current: bool = True):
        """One application span per flow execution, for the operator's APM.

        Attributes are set on exit because run_id is assigned by initialize_run, inside this scope.
        The span carries identifiers only: prompts, completions and component payloads belong to the
        LLM tracer integrations and must never reach the operator's APM, which is also why the error
        attribute is the exception type and not its message. Subgraphs (Loop iterations) are skipped
        so a loop over N items stays one span instead of N.

        That rule is enforced per signal, and this is only the span half: the export filter lives in
        ``ApplicationOnlySpanProcessor``, and the same content is kept off the logs signal by the
        body policy in ``lfx.log.logger``. Neither covers container stdout or the local log file,
        which still carry full messages by design.

        make_current attaches the span to the OTel context so a flow run from inside another flow
        (flow-as-tool, sub-flow components) nests under its caller instead of appearing as a sibling
        of it. It must stay False when the scope wraps an async generator: the context token would be
        attached and detached across the generator's suspension points, which leaks it into whatever
        task resumes the generator.

        The status attribute exists because OTel's StatusCode has three values and a paused run is
        none of them: it did not fail, and calling it OK would tell an operator the work finished
        when a human is still holding it. Span status stays UNSET for a pause so alerting on the
        error rate does not fire, and the attribute carries the distinction.

        A parent that has already ended is turned into a link instead. Several drivers outlive the
        request that started them: the v1 build route hands the work to a task and returns the
        job_id, so the server span is closed before the flow runs, and ``create_task`` copies the
        context regardless. Parenting to it yields a child that starts after its parent finished,
        which renders as a broken trace. Detecting it here rather than asking callers to declare it
        keeps the v2 stream correct for free: its server span stays open for the whole response, so
        it is still a real parent and is left as one.

        Yields a :class:`FlowSpanScope`. Callers that let exceptions propagate can ignore it; a
        driver that catches component failures itself must call ``record_error`` or its run is
        exported as a success.
        """
        scope = FlowSpanScope()
        if otel_trace is None or self._is_subgraph:
            yield scope
            return
        tracer = otel_trace.get_tracer(APPLICATION_TRACER_NAME)
        # is_recording() goes False once a span has ended, which is the signal that this run
        # outlived its request. An empty Context is what makes the replacement a root; without it
        # start_span would pick the dead span up as parent anyway.
        parent = otel_trace.get_current_span()
        parent_context = parent.get_span_context()
        queued_link = get_queued_trace_link()
        if queued_link is not None and not parent.is_recording():
            # A run picked off a queue, carrying the context of the request that queued it on
            # the job row.
            #
            # Checked before the ended-parent branch, and gated on the parent not recording
            # rather than on no span being current. Whatever ended span the worker happens to
            # be holding is not necessarily this run's originator: a worker task started from
            # a request inherits that request's context permanently, so every later run it
            # serves would link back to that first request. The carrier was written for this
            # specific job and is the authoritative answer; an ambient ended span is only a
            # good guess. A live parent still wins over both, below.
            span = tracer.start_span(
                FLOW_EXECUTION_SPAN_NAME,
                context=OtelContext(),
                links=[queued_link],
            )
        elif parent_context.is_valid and not parent.is_recording():
            span = tracer.start_span(
                FLOW_EXECUTION_SPAN_NAME,
                context=OtelContext(),
                links=[otel_trace.Link(parent_context)],
            )
        else:
            span = tracer.start_span(FLOW_EXECUTION_SPAN_NAME)
        # Held on the graph so each component.execute span can name this one as its parent even
        # when it is not current, which is the async-generator path above. Restored rather than
        # cleared, because a caller and async_start can each open one around the same run.
        previous_flow_span = self._flow_span
        self._flow_span = span
        status = "ok"
        try:
            with contextlib.ExitStack() as stack:
                if make_current:
                    # Not end_on_exit: the finally below ends it after the attributes are set.
                    # Neither recording nor status-setting is delegated, because the SDK's version
                    # of both writes the exception message onto the span and that can carry flow data.
                    stack.enter_context(
                        otel_trace.use_span(
                            span, end_on_exit=False, record_exception=False, set_status_on_exception=False
                        )
                    )
                yield scope
        except GraphPausedException:
            # A HITL pause suspends the unit of work; it is not a failed request. The resume is
            # driven through Graph.process by the durable runner, which opens its own span.
            status = "paused"
            raise
        except asyncio.CancelledError:
            # CancelledError is a BaseException, so the handler below does not see it and the
            # span would otherwise report the run as "ok". Reached by a user pressing stop (the
            # job service marks the job CANCELLED and re-raises) and by any asyncio.wait_for
            # ceiling wrapped around a span-carrying run: the v2 build driver, a2a, and the
            # agentic assistant all have one. The run did not finish, so it gets its own value.
            #
            # Span status stays UNSET, which is right for a stop button and arguable for a
            # timeout: a server-imposed ceiling is closer to a fault, and an operator alerting
            # on span error rate will not see it. Left as one value for now because the two are
            # indistinguishable here; the job row (CANCELLED vs FAILED) still tells them apart.
            status = "cancelled"
            raise
        except Exception as exc:
            status = "error"
            error_type = _root_error_type(exc)
            span.set_status(otel_trace.Status(otel_trace.StatusCode.ERROR, error_type))
            span.set_attribute("error.type", error_type)
            raise
        finally:
            self._flow_span = previous_flow_span
            if self.flow_id:
                span.set_attribute("flow_id", str(self.flow_id))
            if self._run_id:
                span.set_attribute("run_id", self._run_id)
            if self.session_id:
                span.set_attribute("session_id", str(self.session_id))
            # Absent rather than "unknown" when nothing set it: a missing attribute is a wiring
            # gap the operator can see, an "unknown" value looks like a protocol we support.
            if (protocol := get_execution_protocol()) is not None:
                span.set_attribute("protocol", protocol)
            # Absent when the caller did not identify itself, same rule as protocol: a missing
            # attribute is "nobody said", which an operator can see and act on.
            if (client := get_execution_client()) is not None:
                span.set_attribute("client", client)
            # A driver that swallowed its own component error exits this scope cleanly, so the
            # only signal is what it recorded on the way out.
            if status == "ok" and scope.error_type is not None:
                status = "error"
                span.set_status(otel_trace.Status(otel_trace.StatusCode.ERROR, scope.error_type))
                span.set_attribute("error.type", scope.error_type)
            span.set_attribute("status", status)
            span.end()

    def _end_all_traces_async(self, outputs: dict[str, Any] | None = None, error: Exception | None = None) -> None:
        # Subgraphs don't end traces - the parent graph owns the trace lifecycle
        if self._is_subgraph:
            return
        task = asyncio.create_task(self.end_all_traces(outputs, error))
        self._end_trace_tasks.add(task)
        task.add_done_callback(self._end_trace_tasks.discard)

    def end_all_traces_in_context(
        self,
        outputs: dict[str, Any] | None = None,
        error: Exception | None = None,
    ) -> Callable:
        # BackgroundTasks run in different context, so we need to copy the context
        context = contextvars.copy_context()

        async def async_end_traces_func():
            coro = self.end_all_traces(outputs, error)
            if sys.version_info >= (3, 11):
                await asyncio.create_task(coro, context=context)
            else:
                # Python 3.10's asyncio.create_task does not accept context=.
                # Invoke create_task inside the captured context so the new
                # Task copies it as its current context.
                task = context.run(asyncio.create_task, coro)
                await task

        return async_end_traces_func

    async def end_all_traces(self, outputs: dict[str, Any] | None = None, error: Exception | None = None) -> None:
        if not self.tracing_service:
            return
        self._end_time = datetime.now(timezone.utc)
        if outputs is None:
            outputs = {}
        outputs |= self.metadata
        await self.tracing_service.end_tracers(outputs, error)

    @property
    def sorted_vertices_layers(self) -> list[list[str]]:
        """Returns the sorted layers of vertex IDs by type.

        Each layer in the returned list contains vertex IDs grouped by their classification,
        such as input, output, session, or state vertices. Sorting is performed if not already done.
        """
        if not self._sorted_vertices_layers:
            self.sort_vertices()
        return self._sorted_vertices_layers

    def define_vertices_lists(self) -> None:
        """Populates internal lists of input, output, session ID, and state vertex IDs.

        Iterates over all vertices and appends their IDs to the corresponding internal lists
        based on their classification.
        """
        for vertex in self.vertices:
            if vertex.is_input:
                self._is_input_vertices.append(vertex.id)
            if vertex.is_output:
                self._is_output_vertices.append(vertex.id)
            if vertex.has_session_id:
                self.has_session_id_vertices.append(vertex.id)
            if vertex.is_state:
                if self._is_state_vertices is None:
                    self._is_state_vertices = []
                self._is_state_vertices.append(vertex.id)

    def _set_inputs(self, input_components: list[str], inputs: dict[str, str], input_type: InputType | None) -> None:
        """Updates input vertices' parameters with the provided inputs, filtering by component list and input type.

        Only vertices whose IDs or display names match the specified input components and whose component type matches
        the input type (unless input type is 'any' or None) are updated. Raises a ValueError if a specified
        vertex is not found.
        """
        for vertex_id in self._is_input_vertices:
            vertex = self.get_vertex(vertex_id)
            if vertex is None:
                msg = f"Vertex {vertex_id} not found"
                raise ValueError(msg)
            # If the vertex is not in the input_components list
            if input_components and (vertex_id not in input_components and vertex.display_name not in input_components):
                continue
            if (
                input_type is not None
                and input_type != "any"
                and vertex.data.get("type") not in INPUT_TYPE_COMPONENT_TYPES.get(input_type, set())
            ):
                continue
            vertex.update_raw_params(inputs, overwrite=True)

    async def _run(
        self,
        *,
        inputs: dict[str, str],
        input_components: list[str],
        input_type: InputType | None,
        outputs: list[str],
        stream: bool,
        session_id: str,
        fallback_to_env_vars: bool,
        event_manager: EventManager | None = None,
        dag_max_concurrency: int | None = None,
    ) -> list[ResultData | None]:
        """Runs the graph with the given inputs.

        Args:
            inputs (Dict[str, str]): The input values for the graph.
            input_components (list[str]): The components to run for the inputs.
            input_type: (Optional[InputType]): The input type.
            outputs (list[str]): The outputs to retrieve from the graph.
            stream (bool): Whether to stream the results or not.
            session_id (str): The session ID for the graph.
            fallback_to_env_vars (bool): Whether to fallback to environment variables.
            event_manager (EventManager | None): The event manager for the graph.
            dag_max_concurrency: Optional positive static-DAG concurrency bound.

        Returns:
            List[Optional["ResultData"]]: The outputs of the graph.
        """
        if input_components and not isinstance(input_components, list):
            msg = f"Invalid components value: {input_components}. Expected list"
            raise ValueError(msg)
        if input_components is None:
            input_components = []

        if not isinstance(inputs.get(INPUT_FIELD_NAME, ""), str):
            msg = f"Invalid input value: {inputs.get(INPUT_FIELD_NAME)}. Expected string"
            raise TypeError(msg)
        if inputs:
            self._set_inputs(input_components, inputs, input_type)
        # Update all the vertices with the session_id
        for vertex_id in self.has_session_id_vertices:
            vertex = self.get_vertex(vertex_id)
            if vertex is None:
                msg = f"Vertex {vertex_id} not found"
                raise ValueError(msg)
            vertex.update_raw_params({"session_id": session_id})
        # Process the graph
        try:
            cache_service = get_chat_service()
            if cache_service and self.flow_id:
                await cache_service.set_cache(self.flow_id, self)
        except Exception:  # noqa: BLE001
            logger.exception("Error setting cache")

        from lfx.graph.graph.dag_scheduler import DagRunContext, finalize_dag_run

        context = DagRunContext() if dag_max_concurrency is not None else None
        run_error = None
        try:
            try:
                # Prioritize the webhook component if it exists
                start_component_id = find_start_component_id(self._is_input_vertices)
                await self.process(
                    start_component_id=start_component_id,
                    fallback_to_env_vars=fallback_to_env_vars,
                    event_manager=event_manager,
                    **(
                        {"dag_max_concurrency": dag_max_concurrency, "_dag_context": context}
                        if context is not None
                        else {}
                    ),
                )
                self.increment_run_count()
                if never_built := never_built_terminal_ids(self):
                    raise ValueError(never_built_message(self, never_built))
            except (GraphPausedException, asyncio.CancelledError):
                # Why: a HITL pause/cancel must propagate UNWRAPPED so the job/runner layer suspends the
                # run instead of finalizing it; wrapping it as ValueError terminalizes the job (LE-1440).
                raise
            except Exception as exc:
                if context is None or not context.eligible:
                    self._end_all_traces_async(error=exc)
                msg = f"Error running graph: {exc}"
                raise ValueError(msg) from exc

            if context is None or not context.eligible:
                self._end_all_traces_async()
            # Get the outputs
            vertex_outputs = []
            for vertex in self.vertices:
                if not vertex.built:
                    continue
                if vertex is None:
                    msg = f"Vertex {vertex_id} not found"
                    raise ValueError(msg)

                if (
                    not vertex.result
                    and not stream
                    and vertex.id not in self.checkpoint_restored_built_ids
                    and hasattr(vertex, "consume_async_generator")
                ):
                    # A vertex restored from a checkpoint already consumed its generator in the original
                    # run; re-consuming here would re-iterate an exhausted/absent iterator and raise.
                    await vertex.consume_async_generator()
                if (not outputs and vertex.is_output) or (vertex.display_name in outputs or vertex.id in outputs):
                    vertex_outputs.append(vertex.result)

            return vertex_outputs  # noqa: TRY300 - finalizer must cover output collection
        except BaseException as exc:
            run_error = exc
            if context is not None and context.eligible:
                context.latch(exc)
            raise
        finally:
            if context is not None and context.eligible:
                await finalize_dag_run(self, context)
                if run_error is None and context.primary is not None:
                    raise context.primary

    async def arun(
        self,
        inputs: list[dict[str, str]],
        *,
        inputs_components: list[list[str]] | None = None,
        types: list[InputType | None] | None = None,
        outputs: list[str] | None = None,
        session_id: str | None = None,
        stream: bool = False,
        fallback_to_env_vars: bool = False,
        event_manager: EventManager | None = None,
        dag_max_concurrency: int | None = None,
    ) -> list[RunOutputs]:
        """Runs the graph with the given inputs via the configured executor."""
        from lfx.execution import Coordinator, aget_default_coordinator
        from lfx.graph.graph.dag_scheduler import validate_dag_max_concurrency

        validate_dag_max_concurrency(dag_max_concurrency)

        coordinator = await aget_default_coordinator()
        dag_options = {}
        if dag_max_concurrency is not None:
            if type(self) is Graph and type(coordinator) is Coordinator:
                dag_options["_dag_max_concurrency"] = dag_max_concurrency
            else:
                logger.warning(
                    "dag_max_concurrency=%s is ignored; falling back to the configured executor. "
                    "Dependency-ready scheduling requires exact Graph and Coordinator types. "
                    "Graph type: %s; coordinator type: %s.",
                    dag_max_concurrency,
                    type(self).__name__,
                    type(coordinator).__name__,
                )
        return await coordinator.run_to_completion(
            self,
            inputs=inputs,
            inputs_components=inputs_components,
            types=types,
            outputs=outputs,
            session_id=session_id,
            stream=stream,
            fallback_to_env_vars=fallback_to_env_vars,
            event_manager=event_manager,
            _use_arun_legacy=True,
            **dag_options,
        )

    async def _arun_legacy(
        self,
        inputs: list[dict[str, str]],
        *,
        inputs_components: list[list[str]] | None = None,
        types: list[InputType | None] | None = None,
        outputs: list[str] | None = None,
        session_id: str | None = None,
        stream: bool = False,
        fallback_to_env_vars: bool = False,
        event_manager: EventManager | None = None,
        dag_max_concurrency: int | None = None,
    ) -> list[RunOutputs]:
        vertex_outputs = []
        if not isinstance(inputs, list):
            inputs = [inputs]
        elif not inputs:
            inputs = [{}]
        # Length of all should be the as inputs length
        # just add empty lists to complete the length
        if inputs_components is None:
            inputs_components = []
        for _ in range(len(inputs) - len(inputs_components)):
            inputs_components.append([])
        if types is None:
            types = []
        if session_id:
            self.session_id = session_id
        for _ in range(len(inputs) - len(types)):
            types.append("chat")  # default to chat
        with self.flow_execution_span():
            for run_inputs, components, input_type in zip(inputs, inputs_components, types, strict=True):
                run_outputs = await self._run(
                    inputs=run_inputs,
                    input_components=components,
                    input_type=input_type,
                    outputs=outputs or [],
                    stream=stream,
                    session_id=session_id or "",
                    fallback_to_env_vars=fallback_to_env_vars,
                    event_manager=event_manager,
                    **({"dag_max_concurrency": dag_max_concurrency} if dag_max_concurrency is not None else {}),
                )
                run_output_object = RunOutputs(inputs=run_inputs, outputs=run_outputs)
                await logger.adebug(f"Run outputs: {run_output_object}")
                vertex_outputs.append(run_output_object)
        return vertex_outputs

    def next_vertex_to_build(self):
        """Returns the next vertex to be built.

        Yields:
            str: The ID of the next vertex to be built.
        """
        yield from chain.from_iterable(self.vertices_layers)

    @property
    def metadata(self):
        """The metadata of the graph.

        Returns:
            dict: The metadata of the graph.
        """
        time_format = "%Y-%m-%d %H:%M:%S %Z"
        return {
            "start_time": self._start_time.strftime(time_format),
            "end_time": self._end_time.strftime(time_format),
            "time_elapsed": f"{(self._end_time - self._start_time).total_seconds()} seconds",
            "flow_id": self.flow_id,
            "flow_name": self.flow_name,
        }

    def build_graph_maps(self, edges: list[CycleEdge] | None = None, vertices: list[Vertex] | None = None) -> None:
        """Builds the adjacency maps for the graph."""
        if edges is None:
            edges = self.edges

        if vertices is None:
            vertices = self.vertices

        self.predecessor_map, self.successor_map = self.build_adjacency_maps(edges)

        self.in_degree_map = self.build_in_degree(edges)
        self.parent_child_map = self.build_parent_child_map(vertices)

    def _held_branch_inactivations(self) -> set[str]:
        """Vertices a source vertex stopped and has not released yet."""
        return set().union(*self.branch_inactivation_sources.values())

    def reset_inactivated_vertices(self, source_vertex_id: str | None = None) -> None:
        """Reactivate inactivated vertices.

        With ``source_vertex_id``, release only the branch stops that completed
        vertex made; a vertex another source still holds stays inactive.
        Inactivations with no recorded source (graphs cached or checkpointed
        before ownership was tracked) keep the legacy behavior and are released
        by any completion. Without a source, every inactivation is reset.
        """
        if source_vertex_id is None:
            self.branch_inactivation_sources.clear()
        else:
            self.branch_inactivation_sources.pop(source_vertex_id, None)
        for vertex_id in self.inactivated_vertices - self._held_branch_inactivations():
            self.mark_vertex(vertex_id, "ACTIVE")

    def mark_all_vertices(self, state: str) -> None:
        """Marks all vertices in the graph."""
        # Every vertex now shares one state, so no earlier branch stop is held.
        self.branch_inactivation_sources.clear()
        for vertex in self.vertices:
            vertex.set_state(state)

    def mark_vertex(self, vertex_id: str, state: str) -> None:
        """Marks a vertex in the graph."""
        vertex = self.get_vertex(vertex_id)
        vertex.set_state(state)
        if state == VertexStates.INACTIVE:
            self.run_manager.remove_from_predecessors(vertex_id)

    def _get_output_names(self, vertex_id: str) -> set[str]:
        return {
            edge.source_handle.name
            for edge in self.edges
            if edge.source_id == vertex_id and getattr(edge.source_handle, "name", None)
        }

    def _collect_branch_vertices(self, vertex_id: str, output_names: set[str] | None = None) -> set[str]:
        visited: set[str] = {vertex_id}

        def walk(current_id: str, *, is_source: bool = False) -> None:
            for edge in self.edges:
                if edge.source_id != current_id:
                    continue
                if is_source and output_names is not None and edge.source_handle.name not in output_names:
                    continue
                child_id = edge.target_id
                if child_id in visited:
                    continue
                visited.add(child_id)
                walk(child_id)

        walk(vertex_id, is_source=True)
        visited.discard(vertex_id)
        return visited

    def _get_vertices_reachable_from_other_outputs(self, vertex_id: str, output_names: set[str]) -> set[str]:
        other_output_names = self._get_output_names(vertex_id) - output_names
        if not other_output_names:
            return set()
        return self._collect_branch_vertices(vertex_id, other_output_names)

    def _still_fed_through_lists(self, router_id: str, stopped_outputs: set[str], skipped: set[str]) -> set[str]:
        """Return the vertices in ``skipped`` that keep running on the sources ``router_id`` left alone.

        A list input takes whatever its sources send. So a vertex keeps running when the stopped outputs
        reach it only through list inputs, and each of those lists still has a source that isn't skipped.

        This applies only to routers that record what they skip for the whole run. Guardrails, Human Input
        and Loop only call ``stop()``, and everything after the output they stop stays skipped.
        """
        if self.get_vertex(router_id).vertex_type not in _RECORDING_ROUTER_TYPES:
            return set()
        # A resumed run knows what was skipped before the pause, but not by which router.
        skipped_by_others = self.conditionally_excluded_vertices - self.conditional_exclusion_sources.get(
            router_id, set()
        )
        skipped_by_others = skipped_by_others.union(
            *(excluded for source_id, excluded in self.conditional_exclusion_sources.items() if source_id != router_id)
        )
        # A vertex that leads back to the router is inside its loop, which the router ends by skipping it.
        leads_back: set[str] = set()
        to_visit = [router_id]
        while to_visit:
            sources = set(self.predecessor_map.get(to_visit.pop(), ())) - leads_back
            leads_back |= sources
            to_visit.extend(sources)
        candidates = skipped - leads_back
        kept: set[str] = set()

        def is_skipped(edge: CycleEdge) -> bool:
            if edge.source_id == router_id:
                return edge.source_handle.name in stopped_outputs
            if edge.source_handle.name in self.conditional_exclusion_outputs.get(edge.source_id, ()):
                return True
            return edge.source_id in (skipped - kept) or edge.source_id in skipped_by_others

        def is_still_fed(vertex_id: str) -> bool:
            sources_by_field: dict[str | None, list[bool]] = defaultdict(list)
            for edge in self.edges:
                if edge.target_id == vertex_id:
                    sources_by_field[edge.target_param].append(is_skipped(edge))
            template = self.get_vertex(vertex_id).data["node"]["template"]
            return all(
                not any(sources) or (not all(sources) and bool((template.get(field) or {}).get("list")))
                for field, sources in sources_by_field.items()
            )

        # Keeping one vertex can give the next one a source again, so repeat until nothing changes.
        while newly_kept := {vertex_id for vertex_id in candidates - kept if is_still_fed(vertex_id)}:
            kept |= newly_kept
        self._kept_after_skip[router_id] |= kept
        return kept

    def sends_nothing(self, vertex: Vertex, output_name: str | None, target_id: str) -> bool:
        """Whether ``vertex`` has nothing to add to a list input of ``target_id`` in this run.

        That is a vertex a router or a ``stop()`` skipped, even after the stop was released, or a router's
        own output that it did not take.
        """
        if output_name in self.conditional_exclusion_outputs.get(vertex.id, ()):
            return True
        if vertex.built:
            return self._is_from_an_earlier_pass(vertex.id, target_id)
        return (
            vertex.id in self.conditionally_excluded_vertices
            or vertex.id in self.branch_skipped_vertices
            or vertex.state == VertexStates.INACTIVE
        )

    def _is_from_an_earlier_pass(self, source_id: str, target_id: str) -> bool:
        """Whether ``source_id`` ran on an earlier loop pass, and ``target_id`` now runs without it.

        That is when a router skipped the source and left the target running only on its other sources.
        A target that the router's taken output reaches still gets the earlier result: an If-Else ends a
        loop by skipping its body, and the body's last result is what the loop produced.
        """
        return any(
            source_id in excluded
            and target_id
            not in self._get_vertices_reachable_from_other_outputs(
                router_id, self.conditional_exclusion_outputs.get(router_id, set())
            )
            for router_id, excluded in self.conditional_exclusion_sources.items()
        )

    def _mark_branch(
        self,
        vertex_id: str,
        state: str,
        visited: set | None = None,
        output_name: str | None = None,
        protected_vertices: set[str] | None = None,
    ) -> set:
        """Marks a branch of the graph."""
        if visited is None:
            visited = set()
        else:
            if state == VertexStates.INACTIVE and vertex_id in (protected_vertices or set()):
                return visited
            self.mark_vertex(vertex_id, state)
        if vertex_id in visited:
            return visited
        visited.add(vertex_id)

        for child_id in self.parent_child_map[vertex_id]:
            # Only child_id that have an edge with the vertex_id through the output_name
            # should be marked
            if output_name:
                edge = self.get_edge(vertex_id, child_id)
                if edge and edge.source_handle.name != output_name:
                    continue
            self._mark_branch(child_id, state, visited, protected_vertices=protected_vertices)
        return visited

    def mark_branch(self, vertex_id: str, state: str, output_name: str | None = None) -> None:
        protected_vertices = None
        if state == VertexStates.INACTIVE and output_name:
            protected_vertices = self._get_vertices_reachable_from_other_outputs(vertex_id, {output_name})
            stopped = self._collect_branch_vertices(vertex_id, {output_name}) - protected_vertices
            protected_vertices |= self._still_fed_through_lists(vertex_id, {output_name}, stopped)
            # An If-Else at Max Iterations stops its other output without recording an exclusion.
            if self.get_vertex(vertex_id).vertex_type == IF_ELSE_TYPE:
                self.conditional_exclusion_outputs[vertex_id] = {output_name}
        visited = self._mark_branch(
            vertex_id=vertex_id,
            state=state,
            output_name=output_name,
            protected_vertices=protected_vertices,
        )
        self._track_branch_inactivation(vertex_id, state, visited - {vertex_id})
        new_predecessor_map, _ = self.build_adjacency_maps(self.edges)
        new_predecessor_map = {k: v for k, v in new_predecessor_map.items() if k in visited}
        if vertex_id in self.cycle_vertices:
            # Remove dependencies that are not in the cycle and have run at least once
            new_predecessor_map = {
                k: [dep for dep in v if dep in self.cycle_vertices and dep in self.run_manager.ran_at_least_once]
                for k, v in new_predecessor_map.items()
            }
        self.run_manager.update_run_state(
            run_predecessors=new_predecessor_map,
            vertices_to_run=self.vertices_to_run,
        )

    def _track_branch_inactivation(self, source_vertex_id: str, state: str, branch_vertices: set[str]) -> None:
        """Record which source holds each stopped vertex so a completion releases only its own stops."""
        if state == VertexStates.INACTIVE:
            stopped = branch_vertices & self.inactivated_vertices
            self.branch_skipped_vertices |= stopped
            if stopped:
                held = self.branch_inactivation_sources.get(source_vertex_id, set())
                self.branch_inactivation_sources[source_vertex_id] = held | stopped
        elif state == VertexStates.ACTIVE:
            remaining = self.branch_inactivation_sources.pop(source_vertex_id, set()) - branch_vertices
            if remaining:
                self.branch_inactivation_sources[source_vertex_id] = remaining
            # start() releases only this source's stops; one another still-running
            # vertex holds on a shared descendant stays in effect.
            for held_vertex_id in branch_vertices & self._held_branch_inactivations():
                self.mark_vertex(held_vertex_id, VertexStates.INACTIVE)

    def _replace_conditional_exclusions(
        self, vertex_id: str, excluded: set[str], output_names: set[str] | None = None
    ) -> None:
        """Replace ``vertex_id``'s conditional exclusions with ``excluded``.

        Any vertices this source previously excluded are cleared first so the routing
        decision can be re-evaluated (e.g. on later cycle iterations where the condition
        may change) before the new set is applied and recorded against the source.
        """
        if vertex_id in self.conditional_exclusion_sources:
            self.conditionally_excluded_vertices -= self.conditional_exclusion_sources.pop(vertex_id)
        self.conditionally_excluded_vertices.update(excluded)
        if excluded:
            self.conditional_exclusion_sources[vertex_id] = excluded
        if output_names is None:
            self.conditional_exclusion_outputs.pop(vertex_id, None)
        else:
            self.conditional_exclusion_outputs[vertex_id] = output_names

    def branch_skips(self) -> dict[str, dict[str, Any]]:
        """Map each conditionally excluded vertex to its router and the outputs that router took.

        A whole-branch exclusion records no outputs, so it reports no taken outputs.
        """
        skips: dict[str, dict[str, Any]] = {}
        excluded_outputs = getattr(self, "conditional_exclusion_outputs", {})
        for source_id, excluded in getattr(self, "conditional_exclusion_sources", {}).items():
            stopped = excluded_outputs.get(source_id)
            source = self.get_vertex(source_id)
            taken = (
                [
                    output["name"]
                    for output in source.outputs
                    if isinstance(output, dict) and output.get("name") and output["name"] not in stopped
                ]
                if stopped is not None
                else []
            )
            for vertex_id in excluded:
                skips[vertex_id] = {"skipped_by": source_id, "taken_outputs": taken}
        return skips

    def exclude_branch_conditionally(self, vertex_id: str, output_name: str | None = None) -> None:
        """Marks a branch as conditionally excluded (for conditional routing).

        This system is separate from the ACTIVE/INACTIVE state used for cycle management:
        - ACTIVE/INACTIVE: Reset after each cycle iteration to allow cycles to continue
        - Conditional exclusion: Persists until explicitly cleared by the same source vertex

        Used by ConditionalRouter to ensure only one branch executes per condition evaluation.
        If this vertex has previously excluded branches, they are cleared first to allow
        re-evaluation on subsequent iterations (e.g., in cycles where condition may change).

        Args:
            vertex_id: The source vertex making the exclusion decision
            output_name: The output name to follow when excluding downstream vertices. A falsy
                value (``None`` or an empty string) excludes the entire downstream branch
                (every output), matching the historical behavior.
        """
        if output_name:
            # A single named output is the multi-branch case with one branch; delegating
            # keeps the "keep shared downstream nodes reachable from a sibling output" logic
            # (e.g. a merge node fed by both branches of an If-Else) in one place.
            self.exclude_branches_conditionally(vertex_id, [output_name])
            return

        # Whole-branch exclusion (no output filter): exclude every descendant.
        self._replace_conditional_exclusions(vertex_id, self._collect_branch_vertices(vertex_id))

    def exclude_branches_conditionally(self, vertex_id: str, output_names: list[str]) -> None:
        """Conditionally exclude several output branches of a single source vertex at once.

        Behaves like :meth:`exclude_branch_conditionally` but accumulates the branches of
        every output in ``output_names`` under one source key, so excluding one branch does
        not clear its siblings. This is required by multi-way routers (e.g. Smart Router)
        that keep a single matched output and must persistently exclude all the others.

        Like the single-branch variant, any previous exclusions from this source vertex are
        cleared first so the decision can be re-evaluated (e.g. on later cycle iterations).

        Args:
            vertex_id: The source vertex making the exclusion decision.
            output_names: The output names whose downstream branches should be excluded.
        """
        # Exclude each requested branch, then keep shared descendants that are still
        # reachable from a non-excluded output (for example, a merge node downstream
        # of both a selected and an unselected branch).
        output_names_set = set(output_names)
        excluded: set[str] = set()
        for output_name in output_names:
            excluded.update(self._collect_branch_vertices(vertex_id, {output_name}))
        excluded -= self._get_vertices_reachable_from_other_outputs(vertex_id, output_names_set)
        # A list input that still has another source keeps running too.
        excluded -= self._still_fed_through_lists(vertex_id, output_names_set, excluded)
        self._replace_conditional_exclusions(vertex_id, excluded, output_names_set)

    def get_edge(self, source_id: str, target_id: str) -> CycleEdge | None:
        """Returns the edge between two vertices."""
        for edge in self.edges:
            if edge.source_id == source_id and edge.target_id == target_id:
                return edge
        return None

    def build_parent_child_map(self, vertices: list[Vertex]):
        parent_child_map = defaultdict(list)
        for vertex in vertices:
            parent_child_map[vertex.id] = [child.id for child in self.get_successors(vertex)]
        return parent_child_map

    def increment_run_count(self) -> None:
        self._runs += 1

    def increment_update_count(self) -> None:
        self._updates += 1

    def __getstate__(self):
        # Get all attributes that are useful in runs.
        # We don't need to save the state_manager because it is
        # a singleton and it is not necessary to save it
        return {
            "_snapshot_history_limit": self._snapshot_history_limit,
            "vertices": self.vertices,
            "edges": self.edges,
            "flow_id": self.flow_id,
            "source_flow_id": self.source_flow_id,
            "runs_stored_flow": self.runs_stored_flow,
            "authorized_legacy_flow_ids": self.authorized_legacy_flow_ids,
            "authorized_extra_file_scopes": self.authorized_extra_file_scopes,
            "flow_name": self.flow_name,
            "description": self.description,
            "user_id": self.user_id,
            "_headless_filesystem_user_id": self._headless_filesystem_user_id,
            "raw_graph_data": self.raw_graph_data,
            "top_level_vertices": self.top_level_vertices,
            "inactivated_vertices": self.inactivated_vertices,
            "branch_inactivation_sources": self.branch_inactivation_sources,
            "run_manager": self.run_manager.to_dict(),
            "_run_id": self._run_id,
            "in_degree_map": self.in_degree_map,
            "parent_child_map": self.parent_child_map,
            "predecessor_map": self.predecessor_map,
            "successor_map": self.successor_map,
            "activated_vertices": self.activated_vertices,
            "vertices_layers": self.vertices_layers,
            "vertices_to_run": self.vertices_to_run,
            "stop_vertex": self.stop_vertex,
            "_run_queue": self._run_queue,
            "_first_layer": self._first_layer,
            "_vertices": self._vertices,
            "_edges": self._edges,
            "_is_input_vertices": self._is_input_vertices,
            "_is_output_vertices": self._is_output_vertices,
            "has_session_id_vertices": self.has_session_id_vertices,
            "_sorted_vertices_layers": self._sorted_vertices_layers,
            "_instantiate_components_on_initialize": self._instantiate_components_on_initialize,
            "branch_skipped_vertices": self.branch_skipped_vertices,
        }

    def _copy_graph(
        self,
        memo: dict,
        *,
        user_id: str | None,
        instantiate_components: bool,
        authorized_extra_file_scopes: frozenset[str],
        before_initialize: Callable[[Graph], None] | None = None,
    ) -> Graph:
        """Copy this graph, optionally binding component construction to one user.

        ``add_nodes_and_edges`` eagerly instantiates every component. Keeping the
        user override on graph construction (instead of stamping it afterward)
        preserves the cold-path constructor contract for components that inspect
        ``_user_id`` during ``__init__``.
        """
        # Check if we've already copied this instance
        if id(self) in memo:
            return memo[id(self)]

        policy_kwargs = self._snapshot_history_kwargs(self.snapshot_history_limit)
        # Passed only when set, so a Graph subclass with an older constructor still copies.
        scope_kwargs = (
            {"authorized_extra_file_scopes": authorized_extra_file_scopes} if authorized_extra_file_scopes else {}
        )
        if self._start is not None and self._end is not None:
            # Deep copy start and end components
            start_copy = copy.deepcopy(self._start, memo)
            end_copy = copy.deepcopy(self._end, memo)
            new_graph = type(self)(
                start=start_copy,
                end=end_copy,
                flow_id=copy.deepcopy(self.flow_id, memo),
                flow_name=copy.deepcopy(self.flow_name, memo),
                description=copy.deepcopy(self.description, memo),
                user_id=user_id,
                instantiate_components=instantiate_components,
                authorized_legacy_flow_ids=self.authorized_legacy_flow_ids,
                **policy_kwargs,
                **scope_kwargs,
            )
            self._verify_snapshot_history_policy(new_graph, self.snapshot_history_limit)
            if before_initialize is not None:
                before_initialize(new_graph)
            new_graph.source_flow_id = copy.deepcopy(self.source_flow_id, memo)
        else:
            # Create a new graph without start and end, binding the requested user
            # before add_nodes_and_edges instantiates request-local components.
            new_graph = type(self)(
                flow_id=copy.deepcopy(self.flow_id, memo),
                flow_name=copy.deepcopy(self.flow_name, memo),
                description=copy.deepcopy(self.description, memo),
                user_id=user_id,
                instantiate_components=instantiate_components,
                authorized_legacy_flow_ids=self.authorized_legacy_flow_ids,
                **policy_kwargs,
                **scope_kwargs,
            )
            self._verify_snapshot_history_policy(new_graph, self.snapshot_history_limit)
            # add_nodes_and_edges synchronously builds FileInput parameters, so
            # trusted public-flow provenance must exist before reconstruction.
            new_graph.source_flow_id = copy.deepcopy(self.source_flow_id, memo)
            # Rebuild parsed graphs from their original frontend shape. ``_vertices``
            # and ``_edges`` have already been flattened by ``process_flow``; using
            # them here would turn grouped children into top-level vertices and
            # change grouped execution/status semantics. Programmatic graphs do not
            # necessarily have raw frontend data, so retain the processed fallback.
            has_raw_graph_data = self.raw_graph_data != {"nodes": [], "edges": []} or not (
                self._vertices or self._edges
            )
            source_graph_data = (
                self.raw_graph_data
                if has_raw_graph_data
                else {
                    "nodes": self._vertices,
                    "edges": self._edges,
                }
            )
            source_graph_data = copy.deepcopy(source_graph_data, memo)
            if has_raw_graph_data:
                # Match cold-path ordering: request-local raw overrides run on
                # the original frontend shape before groups are flattened.
                new_graph.raw_graph_data = source_graph_data
                if before_initialize is not None:
                    before_initialize(new_graph)
                source_graph_data = new_graph.raw_graph_data
            new_graph.add_nodes_and_edges(source_graph_data["nodes"], source_graph_data["edges"])
            if not has_raw_graph_data and before_initialize is not None:
                before_initialize(new_graph)

        new_graph.requires_extension_event_replay = self.requires_extension_event_replay
        new_graph.execution_principal = self.execution_principal
        new_graph.runs_stored_flow = self.runs_stored_flow
        if user_id == self.user_id:
            new_graph._headless_filesystem_user_id = self._headless_filesystem_user_id  # noqa: SLF001

        # Store the newly created object in memo
        memo[id(self)] = new_graph

        return new_graph

    def __deepcopy__(self, memo):
        return self._copy_graph(
            memo,
            user_id=copy.deepcopy(self.user_id, memo),
            instantiate_components=self._instantiate_components_on_initialize,
            authorized_extra_file_scopes=self.authorized_extra_file_scopes,
            before_initialize=None,
        )

    def copy_for_run(
        self,
        *,
        user_id: str | None,
        before_instantiate: Callable[[Graph], None] | None = None,
        authorized_extra_file_scopes: set[str] | frozenset[str] | None = None,
    ) -> Graph:
        """Return an isolated executable graph whose constructors see run defaults.

        ``authorized_extra_file_scopes`` is the server's answer for this run's user. The template's own stamp is
        never inherited: a template is user-agnostic, so a copy for one user must not carry another user's access.

        ``before_instantiate`` can apply request-local raw-parameter overrides
        (for example the implicit streaming value) after frontend-data copying,
        before group flattening and component construction observe them.
        """
        new_graph = self._copy_graph(
            {},
            user_id=user_id,
            instantiate_components=False,
            authorized_extra_file_scopes=frozenset(authorized_extra_file_scopes or ()),
            before_initialize=before_instantiate,
        )
        new_graph._instantiate_components_in_vertices()  # noqa: SLF001
        new_graph._instantiate_components_on_initialize = True  # noqa: SLF001
        return new_graph

    def __setstate__(self, state):
        policy = self._validate_snapshot_history_limit(state.get("_snapshot_history_limit"))
        state["_snapshot_history_limit"] = policy
        # Cache/checkpoint payloads written before lazy warm templates existed
        # must retain the historical eager-instantiation behavior.
        state.setdefault("_instantiate_components_on_initialize", True)
        state.setdefault("requires_extension_event_replay", False)
        # Graphs cached before source-flow provenance was introduced remain
        # loadable and simply have no additional trusted storage namespace.
        state.setdefault("source_flow_id", None)
        state.setdefault("runs_stored_flow", True)
        state.setdefault("authorized_legacy_flow_ids", frozenset())
        state.setdefault("authorized_extra_file_scopes", frozenset())
        state.setdefault("execution_principal", ExecutionPrincipal.unknown())
        state.setdefault("_headless_filesystem_user_id", None)
        state.setdefault("branch_inactivation_sources", {})
        state.setdefault("branch_skipped_vertices", set())
        # __getstate__ omits these too, so a restored graph starts with nothing skipped by a router.
        state.setdefault("conditionally_excluded_vertices", set())
        state.setdefault("conditional_exclusion_sources", {})
        state.setdefault("conditional_exclusion_outputs", {})
        # Filled and used up within one vertex build, so __getstate__ omits it.
        state.setdefault("_kept_after_skip", defaultdict(set))
        # __getstate__ omits end_user_id, so graphs restored from cache/checkpoint
        # payloads need the default for _vertex_result_cache_key to read it safely.
        state.setdefault("end_user_id", None)
        # The caller's error policy is per run, so __getstate__ omits it too.
        state.setdefault("expose_error_details", None)
        run_manager = state["run_manager"]
        if isinstance(run_manager, RunnableVerticesManager):
            state["run_manager"] = run_manager
        else:
            state["run_manager"] = RunnableVerticesManager.from_dict(run_manager)
        self.__dict__.update(state)
        self.__dict__.setdefault("_snapshots", [])
        self.__dict__.setdefault("_call_order", [])
        # Never part of the saved state: a span belongs to the run that opened it.
        self.__dict__.setdefault("_flow_span", None)
        # Nor is the supervisor: a restored graph reads the current settings.
        self.__dict__.setdefault("supervisor", None)
        self.__dict__.setdefault("_supervisor_resolved", False)
        self.vertex_map = {vertex.id: vertex for vertex in self.vertices}
        # Tracing service will be lazily initialized via property when needed
        self.set_run_id(self._run_id)

    @classmethod
    def from_payload(
        cls,
        payload: dict,
        flow_id: str | None = None,
        flow_name: str | None = None,
        user_id: str | None = None,
        context: dict | None = None,
        *,
        instantiate_components: bool = True,
        snapshot_history_limit: int | None = None,
        emit_extension_events: bool = True,
        authorized_legacy_flow_ids: set[str] | frozenset[str] | None = None,
        authorized_extra_file_scopes: set[str] | frozenset[str] | None = None,
    ) -> Graph:
        """Creates a graph from a payload.

        Args:
            payload: The payload to create the graph from.
            flow_id: The ID of the flow.
            flow_name: The flow name.
            user_id: The user ID.
            context: Optional context dictionary for request-specific data.
            instantiate_components: Whether to run component constructors while
                parsing. Warm templates disable this and instantiate only on the
                request-local copy with the authenticated caller identity.
            snapshot_history_limit: None retains full automatic history; 0 disables it;
                a positive built-in integer retains the newest N snapshots per graph.
            emit_extension_events: Whether migration reports should be published
                to the extension event service. Background warm parsing disables
                this because it is not scoped to an active caller.
            authorized_legacy_flow_ids: Server-authorized non-colliding flow IDs
                whose raw legacy storage namespaces remain readable.
            authorized_extra_file_scopes: Server-authorized extra storage scopes for the run's user
                (set before components read their file parameters).

        Returns:
            Graph: The created graph.
        """
        Graph._validate_snapshot_history_limit(snapshot_history_limit)
        from lfx.extension.migration import migrate_flow_payload
        from lfx.services.deps import get_catalog_policy_service
        from lfx.utils.flow_validation import (
            substitute_outdated_component_code_in_place,
            validate_catalog_policy_for_flow,
            validate_flow_for_current_settings,
        )

        payload = normalize_code_for_import(payload)
        if "data" in payload:
            payload = payload["data"]
        # Catalog identity is the exact, case-sensitive stored node.data.type.
        # Validate it before extension migration rewrites legacy identifiers.
        # Reuse this same immutable snapshot below so migrated executable types
        # are checked against the identical policy view without a TOCTOU gap.
        catalog_policy_snapshot = get_catalog_policy_service().snapshot
        validate_catalog_policy_for_flow(payload, snapshot=catalog_policy_snapshot)
        # Rewrite legacy component references in place against the append-only
        # extension migration table.  Best-effort: a corrupt table or unmapped
        # reference produces typed errors on the report but never raises, so
        # flow load remains as forgiving as it was pre-Phase-A.
        migration_report = migrate_flow_payload(payload)
        # Surface every typed error from the report through the standard
        # logger so unmapped or ambiguous component references are not
        # silently dropped.  We log rather than raise because the
        # rewriter is intentionally tolerant -- a partially-broken flow
        # still loads, and the frontend renders missing nodes as red
        # placeholders.  The structured ``code``/``hint`` come from
        # ``ExtensionError`` so log scrapers can parse the payload.
        for migration_error in migration_report.errors:
            # Use %s-style positional formatting consistent with the rest of
            # the extension subsystem so the rendered message is readable
            # without relying on structlog's keyword-binding behavior.
            logger.warning(
                "extension migration: code=%s flow_id=%s location=%s hint=%s message=%s",
                migration_error.code,
                flow_id,
                migration_error.location,
                migration_error.hint,
                migration_error.message,
            )
        # Emit extension events so the frontend can surface migration results.
        if emit_extension_events:
            try:
                from lfx.services.deps import get_extension_events_service

                _svc = get_extension_events_service()
                if _svc is not None:
                    # Per-user keyspace so flow_id / migration error details only
                    # reach the user that loaded the flow; fall back to "global"
                    # for unauthenticated paths (CLI, tests, single-user dev).
                    _keyspace = f"user:{user_id}" if user_id else "global"
                    if migration_report.any_rewritten:
                        _svc.emit(
                            "flow_migrated",
                            {
                                "flow_id": str(flow_id) if flow_id else None,
                                "rewritten_count": migration_report.rewritten_count,
                            },
                            keyspace=_keyspace,
                        )
                    for migration_error in migration_report.errors:
                        _svc.emit(
                            "extension_error",
                            {
                                "flow_id": str(flow_id) if flow_id else None,
                                "code": migration_error.code,
                                "message": migration_error.message,
                                "hint": migration_error.hint,
                                "location": migration_error.location,
                            },
                            keyspace=_keyspace,
                        )
            except Exception:  # noqa: BLE001 -- best-effort emit; never break flow load on an event-bus failure
                logger.warning(
                    "extension.event_emit_failed: failed to emit migration events in from_payload.",
                    exc_info=True,
                )
        # Restricted deployments (allow_custom_components=False) never execute a node's stored
        # code — the build substitutes this server's copy keyed by code hash. Rewrite the code of
        # recognized built-ins whose stored copy has merely drifted across versions, so the
        # validation below passes on its own and the flow builds with this server's component
        # instead of being refused over code it was not going to run. No-op when custom
        # components are allowed or the operator turned the substitution off; a node whose type
        # is not a known server component is left untouched and still refused below.
        # Public routes sanitize before handing the payload to the executor, but a hot extension
        # reload can occur before graph construction. In restricted mode the substitution below
        # may therefore select a newer source generation than the route checked. Re-run the public
        # code-execution gate for the anonymous execution principal against the exact
        # post-substitution bytes and the same registry snapshot, before component instantiation.
        from lfx.services.authorization import PUBLIC_ANONYMOUS_ACTOR_ID

        validate_public_execution = str(user_id) == str(PUBLIC_ANONYMOUS_ACTOR_ID)
        substitute_outdated_component_code_in_place(
            payload,
            validate_public_execution=validate_public_execution,
        )
        # Defense-in-depth: validate here so that no code path can construct
        # a graph with blocked/custom components, even if an API endpoint
        # forgets its own pre-check. Ideally this would live only at the API
        # boundary (middleware or endpoint dependency) so from_payload stays
        # pure deserialization, but a missed endpoint means arbitrary code
        # execution, so we keep this as a safety net.
        validate_flow_for_current_settings(payload, catalog_policy_snapshot=catalog_policy_snapshot)
        try:
            # The extension migrator intentionally rewrites only the nodes at
            # the payload level it receives, while process_flow later flattens
            # inlined nested flows for execution. Build that executable view
            # on a deep copy, migrate it, and enforce the same snapshot so a
            # nested legacy alias cannot bypass a block on its canonical key.
            # Migration errors on this policy-only copy remain best-effort and
            # are not exposed. Skip the work for the default allow-all policy.
            if catalog_policy_snapshot.blocked_component_keys:
                effective_catalog_payload = process_flow(payload)
                migrate_flow_payload(effective_catalog_payload)
                validate_catalog_policy_for_flow(effective_catalog_payload, snapshot=catalog_policy_snapshot)
            vertices = payload["nodes"]
            edges = payload["edges"]
            graph = cls(
                flow_id=flow_id,
                flow_name=flow_name,
                user_id=user_id,
                context=context,
                instantiate_components=instantiate_components,
                authorized_legacy_flow_ids=authorized_legacy_flow_ids,
                **Graph._snapshot_history_kwargs(snapshot_history_limit),
            )
            Graph._verify_snapshot_history_policy(graph, snapshot_history_limit)
            # Set before add_nodes_and_edges: that call builds the file parameters the scopes guard.
            graph.authorized_extra_file_scopes = frozenset(authorized_extra_file_scopes or ())
            graph.add_nodes_and_edges(vertices, edges)
            graph.requires_extension_event_replay = bool(migration_report.any_rewritten or migration_report.errors)
        except KeyError as exc:
            logger.exception("Extension migration replay failed while reading the payload")
            if "nodes" not in payload and "edges" not in payload:
                msg = f"Invalid payload. Expected keys 'nodes' and 'edges'. Found {list(payload.keys())}"
                raise ValueError(msg) from exc

            msg = f"Error while creating graph from payload: {exc}"
            raise ValueError(msg) from exc
        else:
            return graph

    def __eq__(self, /, other: object) -> bool:
        if not isinstance(other, Graph):
            return False
        return self.__repr__() == other.__repr__()

    # update this graph with another graph by comparing the __repr__ of each vertex
    # and if the __repr__ of a vertex is not the same as the other
    # then update the .data of the vertex to the self
    # both graphs have the same vertices and edges
    # but the data of the vertices might be different

    def update_edges_from_vertex(self, other_vertex: Vertex) -> None:
        """Updates the edges of a vertex in the Graph."""
        new_edges = []
        for edge in self.edges:
            if other_vertex.id in {edge.source_id, edge.target_id}:
                continue
            new_edges.append(edge)
        new_edges += other_vertex.edges
        self.edges = new_edges

    def vertex_data_is_identical(self, vertex: Vertex, other_vertex: Vertex) -> bool:
        data_is_equivalent = vertex == other_vertex
        if not data_is_equivalent:
            return False
        return self.vertex_edges_are_identical(vertex, other_vertex)

    @staticmethod
    def vertex_edges_are_identical(vertex: Vertex, other_vertex: Vertex) -> bool:
        same_length = len(vertex.edges) == len(other_vertex.edges)
        if not same_length:
            return False
        return all(edge in other_vertex.edges for edge in vertex.edges)

    def update(self, other: Graph) -> Graph:
        # Existing vertices in self graph
        existing_vertex_ids = {vertex.id for vertex in self.vertices}
        # Vertex IDs in the other graph
        other_vertex_ids = set(other.vertex_map.keys())

        # Find vertices that are in other but not in self (new vertices)
        new_vertex_ids = other_vertex_ids - existing_vertex_ids

        # Find vertices that are in self but not in other (removed vertices)
        removed_vertex_ids = existing_vertex_ids - other_vertex_ids

        # Remove vertices that are not in the other graph
        for vertex_id in removed_vertex_ids:
            with contextlib.suppress(ValueError):
                self.remove_vertex(vertex_id)

        # The order here matters because adding the vertex is required
        # if any of them have edges that point to any of the new vertices
        # By adding them first, them adding the edges we ensure that the
        # edges have valid vertices to point to

        # Add new vertices
        for vertex_id in new_vertex_ids:
            new_vertex = other.get_vertex(vertex_id)
            self._add_vertex(new_vertex)

        # Now update the edges
        for vertex_id in new_vertex_ids:
            new_vertex = other.get_vertex(vertex_id)
            self._update_edges(new_vertex)
            # Graph is set at the end because the edges come from the graph
            # and the other graph is where the new edges and vertices come from
            new_vertex.graph = self

        # Update existing vertices that have changed
        for vertex_id in existing_vertex_ids.intersection(other_vertex_ids):
            self_vertex = self.get_vertex(vertex_id)
            other_vertex = other.get_vertex(vertex_id)
            # If the vertices are not identical, update the vertex
            if not self.vertex_data_is_identical(self_vertex, other_vertex):
                self.update_vertex_from_another(self_vertex, other_vertex)

        self.build_graph_maps()
        self.define_vertices_lists()
        self.increment_update_count()
        return self

    def update_vertex_from_another(self, vertex: Vertex, other_vertex: Vertex) -> None:
        """Updates a vertex from another vertex.

        Args:
            vertex (Vertex): The vertex to be updated.
            other_vertex (Vertex): The vertex to update from.
        """
        vertex.full_data = other_vertex.full_data
        vertex.parse_data()
        # Now we update the edges of the vertex
        self.update_edges_from_vertex(other_vertex)
        vertex.params = {}
        vertex.build_params()
        vertex.graph = self
        # If the vertex is frozen, we don't want
        # to reset the results nor the built attribute
        if not vertex.frozen:
            vertex.built = False
            vertex.result = None
            vertex.artifacts = {}
            vertex.set_top_level(self.top_level_vertices)
        self.reset_all_edges_of_vertex(vertex)

    def reset_all_edges_of_vertex(self, vertex: Vertex) -> None:
        """Resets all the edges of a vertex."""
        for edge in vertex.edges:
            for vid in [edge.source_id, edge.target_id]:
                if vid in self.vertex_map:
                    vertex_ = self.vertex_map[vid]
                    if not vertex_.frozen:
                        vertex_.build_params()

    def _add_vertex(self, vertex: Vertex) -> None:
        """Adds a vertex to the graph."""
        self.vertices.append(vertex)
        self.vertex_map[vertex.id] = vertex

    def add_vertex(self, vertex: Vertex) -> None:
        """Adds a new vertex to the graph."""
        self._add_vertex(vertex)
        self._update_edges(vertex)

    def _update_edges(self, vertex: Vertex) -> None:
        """Updates the edges of a vertex."""
        # Vertex has edges, so we need to update the edges
        for edge in vertex.edges:
            if edge not in self.edges and edge.source_id in self.vertex_map and edge.target_id in self.vertex_map:
                self.edges.append(edge)

    def _build_graph(self) -> None:
        """Builds the graph from the vertices and edges."""
        self.vertices = self._build_vertices()
        self.vertex_map = {vertex.id: vertex for vertex in self.vertices}
        self.edges = self._build_edges()

        # This is a hack to make sure that the LLM vertex is sent to
        # the toolkit vertex
        self._build_vertex_params()
        if self._instantiate_components_on_initialize:
            self._instantiate_components_in_vertices()
        self._set_cache_to_vertices_in_cycle()
        self._set_cache_if_listen_notify_components()
        for vertex in self.vertices:
            if vertex.id in self.cycle_vertices:
                self.run_manager.add_to_cycle_vertices(vertex.id)

    def _get_edges_as_list_of_tuples(self) -> list[tuple[str, str]]:
        """Returns the edges of the graph as a list of tuples.

        Each tuple contains the source and target handle IDs from the edge data.

        Returns:
            list[tuple[str, str]]: List of (source_id, target_id) tuples representing graph edges.
        """
        return [(e["data"]["sourceHandle"]["id"], e["data"]["targetHandle"]["id"]) for e in self._edges]

    def _set_cache_if_listen_notify_components(self) -> None:
        """Disables caching for all vertices if Listen/Notify components are present.

        If the graph contains any Listen or Notify components, caching is disabled for all vertices
        by setting cache=False on their outputs. This ensures proper handling of real-time
        communication between components.
        """
        has_listen_or_notify_component = any(
            vertex.id.split("-")[0] in {"Listen", "Notify"} for vertex in self.vertices
        )
        if has_listen_or_notify_component:
            for vertex in self.vertices:
                vertex.apply_on_outputs(lambda output_object: setattr(output_object, "cache", False))

    def _set_cache_to_vertices_in_cycle(self) -> None:
        """Sets the cache to the vertices in cycle."""
        edges = self._get_edges_as_list_of_tuples()
        cycle_vertices = set(find_cycle_vertices(edges))
        for vertex in self.vertices:
            if vertex.id in cycle_vertices:
                vertex.apply_on_outputs(lambda output_object: setattr(output_object, "cache", False))

    def _instantiate_components_in_vertices(self) -> None:
        """Instantiates the components in the vertices."""
        for vertex in self.vertices:
            vertex.instantiate_component(self.user_id)

    def remove_vertex(self, vertex_id: str) -> None:
        """Removes a vertex from the graph."""
        vertex = self.get_vertex(vertex_id)
        if vertex is None:
            return
        self.vertices.remove(vertex)
        self.vertex_map.pop(vertex_id)
        self.edges = [edge for edge in self.edges if vertex_id not in {edge.source_id, edge.target_id}]

    def _build_vertex_params(self) -> None:
        """Identifies and handles the LLM vertex within the graph."""
        for vertex in self.vertices:
            vertex.build_params()

    def _validate_vertex(self, vertex: Vertex) -> bool:
        """Validates a vertex."""
        # All vertices that do not have edges are invalid
        return len(self.get_vertex_edges(vertex.id)) > 0

    def get_vertex(self, vertex_id: str) -> Vertex:
        """Returns a vertex by id."""
        try:
            return self.vertex_map[vertex_id]
        except KeyError as e:
            msg = f"Vertex {vertex_id} not found"
            raise ValueError(msg) from e

    def get_root_of_group_node(self, vertex_id: str) -> Vertex:
        """Returns the root of a group node."""
        if vertex_id in self.top_level_vertices:
            # Get all vertices with vertex_id as .parent_node_id
            # then get the one at the top
            vertices = [vertex for vertex in self.vertices if vertex.parent_node_id == vertex_id]
            # Now go through successors of the vertices
            # and get the one that none of its successors is in vertices
            for vertex in vertices:
                successors = self.get_all_successors(vertex, recursive=False)
                if not any(successor in vertices for successor in successors):
                    return vertex
        msg = f"Vertex {vertex_id} is not a top level vertex or no root vertex found"
        raise ValueError(msg)

    def get_next_in_queue(self):
        if not self._run_queue:
            return None
        return self._run_queue.popleft()

    def extend_run_queue(self, vertices: list[str]) -> None:
        self._run_queue.extend(vertices)

    async def astep(
        self,
        inputs: InputValueRequest | None = None,
        files: list[str] | None = None,
        user_id: str | None = None,
        event_manager: EventManager | None = None,
        *,
        fallback_to_env_vars: bool = False,
    ):
        if not self._prepared:
            msg = "Graph not prepared. Call prepare() first."
            raise ValueError(msg)
        if not self._run_queue:
            self._end_all_traces_async()
            return Finish()
        vertex_id = self.get_next_in_queue()
        if not vertex_id:
            msg = "No vertex to run"
            raise ValueError(msg)

        # Emit build_start event before building vertex
        if event_manager is not None:
            event_manager.on_build_start(data={"id": vertex_id})

        chat_service = get_chat_service()

        # Provide fallback cache functions if chat service is unavailable
        if chat_service is not None:
            get_cache_func = chat_service.get_cache
            set_cache_func = chat_service.set_cache
        else:
            # Fallback no-op cache functions for tests or when service unavailable
            async def get_cache_func(*args, **kwargs):  # noqa: ARG001
                return CacheMiss()

            async def set_cache_func(*args, **kwargs) -> bool:  # noqa: ARG001
                return True

        vertex_build_result = await self.build_vertex(
            vertex_id=vertex_id,
            user_id=user_id,
            inputs_dict=inputs.model_dump() if inputs and hasattr(inputs, "model_dump") else {},
            files=files,
            get_cache=get_cache_func,
            set_cache=set_cache_func,
            event_manager=event_manager,
            fallback_to_env_vars=fallback_to_env_vars,
        )

        # A caller can enable checkpoints even when driving the graph one step at a time.
        if self.pause_requested and (self.pause_info or {}).get("reason") == "human_input_required":
            await self.check_and_handle_pause()

        next_runnable_vertices = await self.get_next_runnable_vertices(
            self.lock, vertex=vertex_build_result.vertex, cache=False
        )
        if self.stop_vertex and self.stop_vertex in next_runnable_vertices:
            next_runnable_vertices = [self.stop_vertex]
        self.extend_run_queue(next_runnable_vertices)
        self.reset_inactivated_vertices(vertex_id)
        self.reset_activated_vertices()

        if chat_service is not None:
            await chat_service.set_cache(str(self.flow_id or self._run_id), self)
        self._record_snapshot(vertex_id)
        return vertex_build_result

    def get_snapshot(self):
        return copy.deepcopy(
            {
                "run_manager": self.run_manager.to_dict(),
                "run_queue": self._run_queue,
                "vertices_layers": self.vertices_layers,
                "first_layer": self.first_layer,
                "inactive_vertices": self.inactive_vertices,
                "activated_vertices": self.activated_vertices,
            }
        )

    @staticmethod
    def _validate_snapshot_history_limit(limit: int | None) -> int | None:
        if limit is not None:
            if type(limit) is not int:
                msg = "snapshot_history_limit must be None or a built-in int"
                raise TypeError(msg)
            if limit < 0:
                msg = "snapshot_history_limit must be nonnegative"
                raise ValueError(msg)
        return limit

    @property
    def snapshot_history_limit(self) -> int | None:
        """Automatic history per Graph: None is full, 0 disables, N retains newest N."""
        return self._snapshot_history_limit

    @staticmethod
    def _snapshot_history_kwargs(limit: int | None) -> dict[str, int]:
        # Default construction stays compatible with subclasses' old signatures.
        return {} if limit is None else {"snapshot_history_limit": limit}

    @staticmethod
    def _verify_snapshot_history_policy(graph: Graph, limit: int | None) -> None:
        if limit is not None:
            missing = object()
            actual = getattr(graph, "_snapshot_history_limit", missing)
            if type(actual) is not int or actual != limit or getattr(graph, "snapshot_history_limit", missing) != limit:
                msg = "Graph subclass did not preserve snapshot_history_limit"
                raise TypeError(msg)

    def _record_snapshot(self, vertex_id: str | None = None) -> None:
        limit = self._snapshot_history_limit
        if limit != 0:
            self._snapshots.append(self.get_snapshot())
            if limit is not None and len(self._snapshots) > limit:
                del self._snapshots[:-limit]
        if vertex_id:
            self._call_order.append(vertex_id)

    def step(
        self,
        inputs: InputValueRequest | None = None,
        files: list[str] | None = None,
        user_id: str | None = None,
    ):
        """Runs the next vertex in the graph.

        Note:
            This function is a synchronous wrapper around `astep`.
            It creates an event loop if one does not exist.

        Args:
            inputs: The inputs for the vertex. Defaults to None.
            files: The files for the vertex. Defaults to None.
            user_id: The user ID. Defaults to None.
        """
        return run_until_complete(self.astep(inputs, files, user_id))

    def _vertex_result_cache_key(self, vertex_id: str, *, user_id: str | None) -> str:
        """Namespace the vertex result cache key to the executing principal.

        Use the same user that authorizes and builds the vertex. Cached graphs
        can have missing or stale user state. Public and unscoped runs use
        separate namespaces and cannot restore legacy flow-scoped results.
        """
        from lfx.services.authorization import PUBLIC_ANONYMOUS_ACTOR_ID

        user_scope = str(user_id).strip() if user_id is not None else ""
        if user_scope and user_scope != str(PUBLIC_ANONYMOUS_ACTOR_ID):
            # Serving-plane runs execute as a service account on behalf of many
            # end users, so include the end-user identity when one is present.
            end_user_scope = str(self.end_user_id).strip() if self.end_user_id is not None else ""
            if end_user_scope:
                return f"user:{user_scope}:end-user:{end_user_scope}:{vertex_id}"
            return f"user:{user_scope}:{vertex_id}"
        scope = "public" if user_scope == str(PUBLIC_ANONYMOUS_ACTOR_ID) else "unscoped"
        flow_scope = str(self.flow_id).strip() if self.flow_id is not None else ""
        if flow_scope:
            return f"{scope}:flow:{flow_scope}:{vertex_id}"
        return f"{scope}:{vertex_id}"

    def _active_supervisor(self) -> RunSupervisor | None:
        """The supervisor for this run. Settings are read once, so a run doesn't change policy midway."""
        if self.supervisor is None and not self._supervisor_resolved:
            from lfx.graph.supervisor import supervisor_from_settings
            from lfx.services.deps import get_settings_service

            settings_service = get_settings_service()
            if settings_service is not None:
                self.supervisor = supervisor_from_settings(settings_service.settings)
            self._supervisor_resolved = True
        return self.supervisor

    async def build_vertex(
        self,
        vertex_id: str,
        *,
        get_cache: GetCache | None = None,
        set_cache: SetCache | None = None,
        inputs_dict: dict[str, str] | None = None,
        files: list[str] | None = None,
        user_id: str | None = None,
        fallback_to_env_vars: bool = False,
        event_manager: EventManager | None = None,
    ) -> VertexBuildResult:
        """Builds a vertex in the graph.

        Args:
            vertex_id (str): The ID of the vertex to build.
            get_cache (GetCache): A coroutine to get the cache.
            set_cache (SetCache): A coroutine to set the cache.
            inputs_dict (Optional[Dict[str, str]]): Optional dictionary of inputs for the vertex. Defaults to None.
            files: (Optional[List[str]]): Optional list of files. Defaults to None.
            user_id (Optional[str]): Optional user ID. Defaults to None.
            fallback_to_env_vars (bool): Whether to fallback to environment variables. Defaults to False.
            event_manager (Optional[EventManager]): Optional event manager. Defaults to None.

        Returns:
            Tuple: A tuple containing the next runnable vertices, top level vertices, result dictionary,
            parameters, validity flag, artifacts, and the built vertex.

        Raises:
            ValueError: If no result is found for the vertex.
        """
        vertex = self.get_vertex(vertex_id)
        user_scope = str(user_id).strip() if user_id is not None else ""
        if not user_scope and (user_id is not None or self.user_id is not None):
            # Components can fall back to the graph's user when no caller is supplied.
            # Missing or blank caller IDs cannot safely share that result cache.
            get_cache = None
            set_cache = None
        self.run_manager.add_to_vertices_being_run(vertex_id)
        try:
            params = ""
            should_build = False
            # Loop components must always build, even when frozen,
            # because they need to iterate through their data
            is_loop_component = vertex.display_name == "Loop" or vertex.is_loop
            if not vertex.frozen or is_loop_component:
                should_build = True
            else:
                # Frozen results can outlive a role or provider-policy change.
                # Reauthorize before even consulting the result cache so a
                # revoked provider cannot reuse output from an earlier run.
                await vertex.arequire_model_provider_policy(user_id, event_manager=event_manager)
                # Check the cache for the vertex under the principal-scoped key
                if get_cache is not None:
                    cached_result = await get_cache(key=self._vertex_result_cache_key(vertex.id, user_id=user_id))
                else:
                    cached_result = CacheMiss()
                if isinstance(cached_result, CacheMiss):
                    should_build = True
                else:
                    try:
                        cached_vertex_dict = cached_result["result"]
                        # Now set update the vertex with the cached vertex
                        vertex.built = cached_vertex_dict["built"]
                        vertex.artifacts = cached_vertex_dict["artifacts"]
                        vertex.built_object = cached_vertex_dict["built_object"]
                        vertex.built_result = cached_vertex_dict["built_result"]
                        vertex.full_data = cached_vertex_dict["full_data"]
                        vertex.results = cached_vertex_dict["results"]
                        try:
                            vertex.finalize_build()

                            if vertex.result is not None:
                                vertex.result.used_frozen_result = True
                        except Exception:  # noqa: BLE001
                            logger.debug("Error finalizing build", exc_info=True)
                            vertex.built = False
                            should_build = True
                    except KeyError:
                        vertex.built = False
                        should_build = True

            if should_build:
                build = partial(
                    vertex.build,
                    user_id=user_id,
                    inputs=inputs_dict,
                    fallback_to_env_vars=fallback_to_env_vars,
                    files=files,
                    event_manager=event_manager,
                )
                supervisor = self._active_supervisor()
                if supervisor is None:
                    await build()
                else:
                    await supervisor.run_step(self, vertex, build)
                if set_cache is not None:
                    vertex_dict = {
                        "built": vertex.built,
                        "results": vertex.results,
                        "artifacts": vertex.artifacts,
                        "built_object": vertex.built_object,
                        "built_result": vertex.built_result,
                        "full_data": vertex.full_data,
                    }

                    await set_cache(key=self._vertex_result_cache_key(vertex.id, user_id=user_id), data=vertex_dict)

        except Exception as exc:
            if not isinstance(exc, ComponentBuildError):
                await logger.aexception("Error building Component")
            raise

        if vertex.result is not None:
            params = f"{vertex.built_object_repr()}{params}"
            valid = True
            result_dict = vertex.result
            artifacts = vertex.artifacts
        else:
            msg = f"Error building Component: no result found for vertex {vertex_id}"
            raise ValueError(msg)

        return VertexBuildResult(
            result_dict=result_dict, params=params, valid=valid, artifacts=artifacts, vertex=vertex
        )

    def get_vertex_edges(
        self,
        vertex_id: str,
        *,
        is_target: bool | None = None,
        is_source: bool | None = None,
    ) -> list[CycleEdge]:
        """Returns a list of edges for a given vertex."""
        # The idea here is to return the edges that have the vertex_id as source or target
        # or both
        return [
            edge
            for edge in self.edges
            if (edge.source_id == vertex_id and is_source is not False)
            or (edge.target_id == vertex_id and is_target is not False)
        ]

    def get_vertices_with_target(self, vertex_id: str) -> list[Vertex]:
        """Returns the vertices connected to a vertex."""
        vertices: list[Vertex] = []
        for edge in self.edges:
            if edge.target_id == vertex_id:
                vertex = self.get_vertex(edge.source_id)
                if vertex is None:
                    continue
                vertices.append(vertex)
        return vertices

    async def process(
        self,
        *,
        fallback_to_env_vars: bool,
        start_component_id: str | None = None,
        event_manager: EventManager | None = None,
        dag_max_concurrency: int | None = None,
        _dag_context=None,
    ) -> Graph:
        """Processes the graph with vertices in each layer run in parallel."""
        from lfx.graph.graph.dag_scheduler import (
            DagRunContext,
            execute_dependency_ready,
            finalize_dag_run,
            inspect_dag_candidate,
            select_dag_candidate,
            validate_dag_max_concurrency,
        )

        validate_dag_max_concurrency(dag_max_concurrency)
        candidate = inspect_dag_candidate(self) if dag_max_concurrency is not None else "default path"
        has_webhook_component = "webhook" in start_component_id.lower() if start_component_id else False
        if self.resumed_from_checkpoint:
            # A full re-sort would reset the restored run state and re-queue built vertices.
            first_layer = self.resume_first_layer()
        else:
            first_layer = self.sort_vertices(start_component_id=start_component_id)
        vertex_task_run_count: dict[str, int] = {}
        to_process = deque(first_layer)
        layer_index = 0
        chat_service = get_chat_service()

        # Provide fallback cache functions if chat service is unavailable
        if chat_service is not None:
            get_cache_func = chat_service.get_cache
            set_cache_func = chat_service.set_cache
        else:
            # Fallback no-op cache functions for tests or when service unavailable
            async def get_cache_func(*args, **kwargs):  # noqa: ARG001
                return CacheMiss()

            async def set_cache_func(*args, **kwargs) -> bool:  # noqa: ARG001
                return True

        selection = select_dag_candidate(self, candidate, first_layer) if not isinstance(candidate, str) else candidate
        if not isinstance(selection, str):
            context = _dag_context if _dag_context is not None else DagRunContext()
            context.eligible = True
            try:
                context.initialization_attempted = True
                await self.initialize_run()
                await execute_dependency_ready(
                    self,
                    selection,
                    max_concurrency=dag_max_concurrency,
                    build_kwargs={
                        "user_id": self.user_id,
                        "inputs_dict": {},
                        "fallback_to_env_vars": fallback_to_env_vars,
                        "get_cache": get_cache_func,
                        "set_cache": set_cache_func,
                        "event_manager": event_manager,
                        "has_webhook_component": has_webhook_component,
                    },
                    context=context,
                )
            except BaseException as exc:  # noqa: BLE001 - drain/finalize every terminal outcome
                context.latch(exc)
            finally:
                if _dag_context is None:
                    await finalize_dag_run(self, context)
            if context.primary is not None:
                raise context.primary
            return self

        await self.initialize_run()
        lock = asyncio.Lock()
        while to_process:
            current_batch = list(to_process)
            # Log before spawning tasks so cancellation reaches them through the gather.
            await logger.adebug(f"Running layer {layer_index} with {len(current_batch)} tasks, {current_batch}")
            await self.check_and_handle_pause()
            to_process.clear()  # Clear the deque for new items
            tasks = []
            for vertex_id in current_batch:
                vertex = self.get_vertex(vertex_id)
                task = asyncio.create_task(
                    self.build_vertex(
                        vertex_id=vertex_id,
                        user_id=self.user_id,
                        inputs_dict={},
                        fallback_to_env_vars=fallback_to_env_vars,
                        get_cache=get_cache_func,
                        set_cache=set_cache_func,
                        event_manager=event_manager,
                    ),
                    name=f"{vertex.id} Run {vertex_task_run_count.get(vertex_id, 0)}",
                )
                tasks.append(task)
                vertex_task_run_count[vertex_id] = vertex_task_run_count.get(vertex_id, 0) + 1

            try:
                next_runnable_vertices = await self._execute_tasks(
                    tasks, lock=lock, has_webhook_component=has_webhook_component
                )
            except Exception:
                await logger.aexception(f"Error executing tasks in layer {layer_index}")
                raise
            if not next_runnable_vertices:
                break
            to_process.extend(next_runnable_vertices)
            layer_index += 1

        await logger.adebug("Graph processing complete")
        return self

    def find_next_runnable_vertices(self, vertex_successors_ids: list[str]) -> list[str]:
        """Determines the next set of runnable vertices from a list of successor vertex IDs.

        For each successor, if it is not runnable, recursively finds its runnable
        predecessors; otherwise, includes the successor itself. Returns a sorted list of all such vertex IDs.
        """
        next_runnable_vertices = set()
        for v_id in sorted(vertex_successors_ids):
            if not self.is_vertex_runnable(v_id):
                next_runnable_vertices.update(self.find_runnable_predecessors_for_successor(v_id))
            else:
                next_runnable_vertices.add(v_id)

        return sorted(next_runnable_vertices)

    async def get_next_runnable_vertices(self, lock: asyncio.Lock, vertex: Vertex, *, cache: bool = True) -> list[str]:
        """Determines the next set of runnable vertex IDs after a vertex completes execution.

        If the completed vertex is a state vertex, any recently activated state vertices are also included.
        Updates the run manager to reflect the new runnable state and optionally caches the updated graph state.

        Args:
            lock: An asyncio lock for thread-safe updates.
            vertex: The vertex that has just finished execution.
            cache: If True, caches the updated graph state.

        Returns:
            A list of vertex IDs that are ready to be executed next.
        """
        v_id = vertex.id
        v_successors_ids = [*vertex.successors_ids, *self._kept_after_skip.pop(v_id, ())]
        self.run_manager.ran_at_least_once.add(v_id)
        async with lock:
            self.run_manager.remove_vertex_from_runnables(v_id)
            next_runnable_vertices = self.find_next_runnable_vertices(v_successors_ids)

            for next_v_id in set(next_runnable_vertices):  # Use set to avoid duplicates
                if next_v_id == v_id:
                    next_runnable_vertices.remove(v_id)
                else:
                    self.run_manager.add_to_vertices_being_run(next_v_id)
            if cache and self.flow_id is not None:
                set_cache_coro = partial(get_chat_service().set_cache, key=self.flow_id)
                await set_cache_coro(data=self, lock=lock)
        if vertex.is_state:
            next_runnable_vertices.extend(self.activated_vertices)
        return next_runnable_vertices

    async def _log_vertex_build_from_exception(self, vertex_id: str, result: Exception) -> None:
        """Logs detailed information about a vertex build exception.

        Formats the exception message and stack trace, constructs an error output,
        and records the failure using the vertex build logging system.
        """
        if not self.persist_messages:
            # Ephemeral (anonymous serving) run: vertex-build rows retain component
            # params and outputs, so the no-persist contract covers them too.
            return
        if isinstance(result, ComponentBuildError):
            params = result.message
            tb = result.formatted_traceback
        else:
            from lfx.utils.exceptions import format_exception_message

            tb = traceback.format_exc()
            await logger.aexception("Error building Component")

            params = format_exception_message(result)
        message = {"errorMessage": params, "stackTrace": tb}
        vertex = self.get_vertex(vertex_id)
        output_label = vertex.outputs[0]["name"] if vertex.outputs else "output"
        outputs = {output_label: OutputValue(message=message, type="error")}
        result_data_response = {
            "results": {},
            "outputs": outputs,
            "logs": {},
            "message": {},
            "artifacts": {},
            "timedelta": None,
            "duration": None,
            "used_frozen_result": False,
        }

        await log_vertex_build(
            flow_id=self.flow_id or "",
            vertex_id=vertex_id or "errors",
            valid=False,
            params=params,
            data=result_data_response,
            artifacts={},
            job_id=self._run_id if self._run_id else None,
        )

    async def _record_vertex_build_result(self, result: VertexBuildResult) -> None:
        if self.flow_id is not None and self.persist_messages:
            await log_vertex_build(
                flow_id=self.flow_id,
                vertex_id=result.vertex.id,
                valid=result.valid,
                params=result.params,
                data=result.result_dict,
                artifacts=result.artifacts,
                job_id=self._run_id if self._run_id else None,
            )

    async def _emit_vertex_build_result(self, result: VertexBuildResult, next_vertices_ids: list[str]) -> None:
        from lfx.graph.utils import emit_vertex_build_event

        if self.flow_id is not None:
            await emit_vertex_build_event(
                flow_id=self.flow_id,
                vertex_id=result.vertex.id,
                valid=result.valid,
                params=result.params,
                data_dict=result.result_dict,
                artifacts_dict=result.artifacts,
                next_vertices_ids=next_vertices_ids,
                top_level_vertices=self.get_top_level_vertices(next_vertices_ids),
                inactivated_vertices=list(self.inactivated_vertices.union(self.conditionally_excluded_vertices)),
            )

    async def _execute_tasks(
        self, tasks: list[asyncio.Task], lock: asyncio.Lock, *, has_webhook_component: bool = False
    ) -> list[str]:
        """Executes tasks in parallel, handling exceptions for each task.

        Args:
            tasks: List of tasks to execute
            lock: Async lock for synchronization
            has_webhook_component: Whether the graph has a webhook component
        """
        results = []
        completed_tasks = await asyncio.gather(*tasks, return_exceptions=True)
        vertices: list[Vertex] = []
        # Store build results for SSE emission after calculating next_runnable_vertices
        build_results: dict[str, VertexBuildResult] = {}

        for i, result in enumerate(completed_tasks):
            task_name = tasks[i].get_name()
            vertex_id = tasks[i].get_name().split(" ")[0]

            if isinstance(result, Exception):
                await logger.aerror(f"Task {task_name} failed with exception: {result}")
                if has_webhook_component:
                    await self._log_vertex_build_from_exception(vertex_id, result)

                # Cancel all remaining tasks
                for t in tasks[i + 1 :]:
                    t.cancel()
                raise result
            if isinstance(result, VertexBuildResult):
                await self._record_vertex_build_result(result)
                if self.flow_id is not None:
                    build_results[result.vertex.id] = result

                vertices.append(result.vertex)
            else:
                msg = f"Invalid result from task {task_name}: {result}"
                raise TypeError(msg)

        for v in vertices:
            # set all executed vertices as non-runnable to not run them again.
            # they could be calculated as predecessor or successors of parallel vertices
            # This could usually happen with input vertices like ChatInput
            self.run_manager.remove_vertex_from_runnables(v.id)

            await logger.adebug(f"Vertex {v.id}, result: {v.built_result}, object: {v.built_object}")

        for v in vertices:
            next_runnable_vertices = await self.get_next_runnable_vertices(lock, vertex=v, cache=False)
            results.extend(next_runnable_vertices)

            # Emit SSE event with complete data including next_vertices_ids
            if self.flow_id is not None and v.id in build_results:
                await self._emit_vertex_build_result(build_results[v.id], next_runnable_vertices)

        return list(set(results))

    def topological_sort(self) -> list[Vertex]:
        """Performs a topological sort of the vertices in the graph.

        Returns:
            List[Vertex]: A list of vertices in topological order.

        Raises:
            ValueError: If the graph contains a cycle.
        """
        # States: 0 = unvisited, 1 = visiting, 2 = visited
        state = dict.fromkeys(self.vertices, 0)
        sorted_vertices = []

        def dfs(vertex) -> None:
            if state[vertex] == 1:
                # We have a cycle
                msg = "Graph contains a cycle, cannot perform topological sort"
                raise ValueError(msg)
            if state[vertex] == 0:
                state[vertex] = 1
                for edge in vertex.edges:
                    if edge.source_id == vertex.id:
                        dfs(self.get_vertex(edge.target_id))
                state[vertex] = 2
                sorted_vertices.append(vertex)

        # Visit each vertex
        for vertex in self.vertices:
            if state[vertex] == 0:
                dfs(vertex)

        return list(reversed(sorted_vertices))

    def generator_build(self) -> Generator[Vertex, None, None]:
        """Builds each vertex in the graph and yields it."""
        sorted_vertices = self.topological_sort()
        logger.debug("There are %s vertices in the graph", len(sorted_vertices))
        yield from sorted_vertices

    def get_predecessors(self, vertex):
        """Returns the predecessors of a vertex."""
        return [self.get_vertex(source_id) for source_id in self.predecessor_map.get(vertex.id, [])]

    def get_all_successors(self, vertex: Vertex, *, recursive=True, flat=True, visited=None):
        """Returns all successors of a given vertex, optionally recursively and as a flat or nested list.

        Args:
            vertex: The vertex whose successors are to be retrieved.
            recursive: If True, retrieves successors recursively; otherwise, only immediate successors.
            flat: If True, returns a flat list of successors; if False, returns a nested list structure.
            visited: Internal set used to track visited vertices and prevent cycles.

        Returns:
            A list of successor vertices, either flat or nested depending on the `flat` parameter.
        """
        if visited is None:
            visited = set()

        # Prevent revisiting vertices to avoid infinite loops in cyclic graphs
        if vertex in visited:
            return []

        visited.add(vertex)

        successors = vertex.successors
        if not successors:
            return []

        successors_result = []

        for successor in successors:
            if recursive:
                next_successors = self.get_all_successors(successor, recursive=recursive, flat=flat, visited=visited)
                if flat:
                    successors_result.extend(next_successors)
                else:
                    successors_result.append(next_successors)
            if flat:
                successors_result.append(successor)
            else:
                successors_result.append([successor])

        if not flat and successors_result:
            return [successors, *successors_result]

        return successors_result

    def get_successors(self, vertex: Vertex) -> list[Vertex]:
        """Returns the immediate successor vertices of the given vertex.

        Args:
            vertex: The vertex whose successors are to be retrieved.

        Returns:
            A list of vertices that are direct successors of the specified vertex.
        """
        return [self.get_vertex(target_id) for target_id in self.successor_map.get(vertex.id, set())]

    def get_all_predecessors(self, vertex: Vertex, *, recursive: bool = True) -> list[Vertex]:
        """Retrieves all predecessor vertices of a given vertex.

        If `recursive` is True, returns both direct and indirect predecessors by
        traversing the graph recursively. If False, returns only the immediate predecessors.
        """
        _predecessors = self.predecessor_map.get(vertex.id, [])
        predecessors = [self.get_vertex(v_id) for v_id in _predecessors]
        if recursive:
            for predecessor in _predecessors:
                predecessors.extend(self.get_all_predecessors(self.get_vertex(predecessor), recursive=recursive))
        else:
            predecessors.extend([self.get_vertex(predecessor) for predecessor in _predecessors])
        return predecessors

    def get_vertex_neighbors(self, vertex: Vertex) -> dict[Vertex, int]:
        """Returns a dictionary mapping each direct neighbor of a vertex to the count of connecting edges.

        A neighbor is any vertex directly connected to the input vertex, either as a source or target.
        The count reflects the number of edges between the input vertex and each neighbor.
        """
        neighbors: dict[Vertex, int] = {}
        for edge in self.edges:
            if edge.source_id == vertex.id:
                neighbor = self.get_vertex(edge.target_id)
                if neighbor is None:
                    continue
                if neighbor not in neighbors:
                    neighbors[neighbor] = 0
                neighbors[neighbor] += 1
            elif edge.target_id == vertex.id:
                neighbor = self.get_vertex(edge.source_id)
                if neighbor is None:
                    continue
                if neighbor not in neighbors:
                    neighbors[neighbor] = 0
                neighbors[neighbor] += 1
        return neighbors

    @property
    def cycles(self):
        if self._cycles is None:
            if self._start is None:
                self._cycles = []
            else:
                entry_vertex = self._start.get_id()
                edges = [(e["data"]["sourceHandle"]["id"], e["data"]["targetHandle"]["id"]) for e in self._edges]
                self._cycles = find_all_cycle_edges(entry_vertex, edges)
        return self._cycles

    @property
    def cycle_vertices(self):
        if self._cycle_vertices is None:
            edges = self._get_edges_as_list_of_tuples()
            self._cycle_vertices = set(find_cycle_vertices(edges))
        return self._cycle_vertices

    def _build_edges(self) -> list[CycleEdge]:
        """Builds the edges of the graph, in the flow's edge order, without duplicates."""
        # Edge takes two vertices as arguments, so we need to build the vertices first
        # and then build the edges
        # if we can't find a vertex, we raise an error
        # A dict, not a set: a set's order follows the hash seed, and list inputs read this order.
        edges: dict[CycleEdge | Edge, None] = {}
        for edge in self._edges:
            new_edge = self.build_edge(edge)
            edges.setdefault(new_edge, None)
        if self.vertices and not edges:
            logger.warning("Graph has vertices but no edges")
        return list(cast("Iterable[CycleEdge]", edges))

    def build_edge(self, edge: EdgeData) -> CycleEdge | Edge:
        source = self.get_vertex(edge["source"])
        target = self.get_vertex(edge["target"])

        if source is None:
            msg = f"Source vertex {edge['source']} not found"
            raise ValueError(msg)
        if target is None:
            msg = f"Target vertex {edge['target']} not found"
            raise ValueError(msg)
        if any(v in self.cycle_vertices for v in [source.id, target.id]):
            new_edge: CycleEdge | Edge = CycleEdge(source, target, edge)
        else:
            new_edge = Edge(source, target, edge)
        return new_edge

    @staticmethod
    def _get_vertex_class(node_type: str, node_base_type: str, node_id: str) -> type[Vertex]:
        """Returns the node class based on the node type."""
        # First we check for the node_base_type
        node_name = node_id.split("-")[0]
        if node_name in InterfaceComponentTypes or node_type in InterfaceComponentTypes:
            return InterfaceVertex
        if node_name in {"SharedState", "Notify", "Listen"}:
            return StateVertex
        if node_base_type in lazy_load_vertex_dict.vertex_type_map:
            return lazy_load_vertex_dict.vertex_type_map[node_base_type]
        if node_name in lazy_load_vertex_dict.vertex_type_map:
            return lazy_load_vertex_dict.vertex_type_map[node_name]

        if node_type in lazy_load_vertex_dict.vertex_type_map:
            return lazy_load_vertex_dict.vertex_type_map[node_type]
        return Vertex

    def _build_vertices(self) -> list[Vertex]:
        """Builds the vertices of the graph."""
        vertices: list[Vertex] = []
        for frontend_data in self._vertices:
            if frontend_data.get("type") == NodeTypeEnum.NoteNode:
                continue
            try:
                vertex_instance = self.get_vertex(frontend_data["id"])
            except ValueError:
                vertex_instance = self._create_vertex(frontend_data)
            vertices.append(vertex_instance)

        return vertices

    def _create_vertex(self, frontend_data: NodeData):
        vertex_data = frontend_data["data"]
        vertex_type: str = vertex_data["type"]
        vertex_base_type: str = vertex_data["node"]["template"]["_type"]
        if "id" not in vertex_data:
            msg = f"Vertex data for {vertex_data['display_name']} does not contain an id"
            raise ValueError(msg)

        vertex_class = self._get_vertex_class(vertex_type, vertex_base_type, vertex_data["id"])

        vertex_instance = vertex_class(frontend_data, graph=self)
        vertex_instance.set_top_level(self.top_level_vertices)
        return vertex_instance

    def prepare(self, stop_component_id: str | None = None, start_component_id: str | None = None):
        self.initialize()
        if stop_component_id and start_component_id:
            msg = "You can only provide one of stop_component_id or start_component_id"
            raise ValueError(msg)

        if stop_component_id or start_component_id:
            try:
                first_layer = self.sort_vertices(stop_component_id, start_component_id)
            except Exception:  # noqa: BLE001
                logger.exception("Error sorting vertices")
                first_layer = self.sort_vertices()
        else:
            first_layer = self.sort_vertices()

        for vertex_id in first_layer:
            self.run_manager.add_to_vertices_being_run(vertex_id)
            if vertex_id in self.cycle_vertices:
                self.run_manager.add_to_cycle_vertices(vertex_id)
        self._first_layer = sorted(first_layer)
        self._run_queue = deque(self._first_layer)
        self._prepared = True
        self._record_snapshot()
        return self

    @staticmethod
    def get_children_by_vertex_type(vertex: Vertex, vertex_type: str) -> list[Vertex]:
        """Returns the children of a vertex based on the vertex type."""
        children = []
        vertex_types = [vertex.data["type"]]
        if "node" in vertex.data:
            vertex_types += vertex.data["node"]["base_classes"]
        if vertex_type in vertex_types:
            children.append(vertex)
        return children

    def __repr__(self) -> str:
        vertex_ids = [vertex.id for vertex in self.vertices]
        edges_repr = "\n".join([f"  {edge.source_id} --> {edge.target_id}" for edge in self.edges])

        return (
            f"Graph Representation:\n"
            f"----------------------\n"
            f"Vertices ({len(vertex_ids)}):\n"
            f"  {', '.join(map(str, vertex_ids))}\n\n"
            f"Edges ({len(self.edges)}):\n"
            f"{edges_repr}"
        )

    def __hash__(self) -> int:
        """Return hash of the graph based on its string representation."""
        return hash(self.__repr__())

    def get_vertex_predecessors_ids(self, vertex_id: str) -> list[str]:
        """Get the predecessor IDs of a vertex."""
        return [v.id for v in self.get_predecessors(self.get_vertex(vertex_id))]

    def get_vertex_successors_ids(self, vertex_id: str) -> list[str]:
        """Get the successor IDs of a vertex."""
        return [v.id for v in self.get_vertex(vertex_id).successors]

    def get_vertex_input_status(self, vertex_id: str) -> bool:
        """Check if a vertex is an input vertex."""
        return self.get_vertex(vertex_id).is_input

    def get_parent_map(self) -> dict[str, str | None]:
        """Get the parent node map for all vertices."""
        return {vertex.id: vertex.parent_node_id for vertex in self.vertices}

    def get_vertex_ids(self) -> list[str]:
        """Get all vertex IDs in the graph."""
        return [vertex.id for vertex in self.vertices]

    def get_terminal_nodes(self) -> list[str]:
        """Returns vertex IDs that are terminal nodes (not source of any edge).

        Terminal nodes are vertices that have no outgoing edges - they are not
        listed as source_id in any of the graph's edges.

        Returns:
            list[str]: List of vertex IDs that are terminal nodes.
        """
        return [vertex.id for vertex in self.vertices if not self.successor_map.get(vertex.id, [])]

    def _orphaned_tool_vertex_ids(self) -> set[str]:
        """Tool-mode components with no consumer, excluded from scheduling.

        A tool-mode component's only output is the synthetic ``component_as_tool`` Tool, meaningful
        only when wired into a consumer (an Agent). With no successor it is a leftover — typically a
        tool left behind after its Agent was deleted — and building it standalone runs its underlying
        logic with no inputs (e.g. a URL fetch with no URL), raising a ComponentBuildError that fails
        the whole run. Skipping it keeps the rest of the flow runnable.
        """
        orphaned: set[str] = set()
        for vertex in self.vertices:
            data = getattr(vertex, "data", None)
            node = data.get("node") if isinstance(data, dict) else None
            if isinstance(node, dict) and node.get("tool_mode") and not self.successor_map.get(vertex.id):
                orphaned.add(vertex.id)
        return orphaned

    def sort_vertices(
        self,
        stop_component_id: str | None = None,
        start_component_id: str | None = None,
    ) -> list[str]:
        """Sorts the vertices in the graph."""
        # Every run sorts before it builds; an uncontrolled cycle makes the whole flow invalid.
        if self.is_cyclic:
            check_cycles_are_controlled(self)
        self.branch_skipped_vertices = set()
        self.mark_all_vertices("ACTIVE")

        first_layer, remaining_layers = get_sorted_vertices(
            vertices_ids=self.get_vertex_ids(),
            cycle_vertices=self.cycle_vertices,
            stop_component_id=stop_component_id,
            start_component_id=start_component_id,
            graph_dict=self.__to_dict(),
            in_degree_map=self.in_degree_map,
            successor_map=self.successor_map,
            predecessor_map=self.predecessor_map,
            is_input_vertex=self.get_vertex_input_status,
            get_vertex_predecessors=self.get_vertex_predecessors_ids,
            get_vertex_successors=self.get_vertex_successors_ids,
            is_cyclic=self.is_cyclic,
            loop_entry_ids=self._loop_entry_vertex_ids() if self._is_subgraph and self.is_cyclic else None,
        )

        # A run that explicitly targets the tool-mode node (the node's play button sets
        # stop/start to it) is the user inspecting its toolset output — never skip that one.
        orphaned_tools = self._orphaned_tool_vertex_ids() - {stop_component_id, start_component_id}
        if orphaned_tools:
            first_layer = [vertex_id for vertex_id in first_layer if vertex_id not in orphaned_tools]
            remaining_layers = [
                [vertex_id for vertex_id in layer if vertex_id not in orphaned_tools] for layer in remaining_layers
            ]

        self.increment_run_count()
        self._sorted_vertices_layers = [first_layer, *remaining_layers]
        self.vertices_layers = remaining_layers
        self.vertices_to_run = set(chain.from_iterable([first_layer, *remaining_layers]))
        self.build_run_map()
        self._first_layer = first_layer
        return first_layer

    def _loop_entry_vertex_ids(self) -> list[str]:
        """Loops whose only incoming edges are their own feedback, as in a loop-body subgraph.

        Such a Loop received its items from outside the graph, so a run must start there. No other
        vertex leads to it, so a sort that does not start there never reaches it.
        """
        entry_ids = []
        for vertex in self.vertices:
            if not vertex.is_loop:
                continue
            feedback_inputs = {output["name"] for output in vertex.outputs if output.get("allows_loop")}
            if vertex.incoming_edges and all(
                getattr(edge.target_handle, "field_name", None) in feedback_inputs for edge in vertex.incoming_edges
            ):
                entry_ids.append(vertex.id)
        return entry_ids

    @staticmethod
    def sort_interface_components_first(vertices_layers: list[list[str]]) -> list[list[str]]:
        """Sorts the vertices in the graph so that vertices containing ChatInput or ChatOutput come first."""

        def contains_interface_component(vertex):
            return any(component.value in vertex for component in InterfaceComponentTypes)

        # Sort each inner list so that vertices containing ChatInput or ChatOutput come first
        return [
            sorted(
                inner_list,
                key=lambda vertex: not contains_interface_component(vertex),
            )
            for inner_list in vertices_layers
        ]

    def sort_by_avg_build_time(self, vertices_layers: list[list[str]]) -> list[list[str]]:
        """Sorts the vertices in the graph so that vertices with the lowest average build time come first."""

        def sort_layer_by_avg_build_time(vertices_ids: list[str]) -> list[str]:
            """Sorts the vertices in the graph so that vertices with the lowest average build time come first."""
            if len(vertices_ids) == 1:
                return vertices_ids
            vertices_ids.sort(key=lambda vertex_id: self.get_vertex(vertex_id).avg_build_time)

            return vertices_ids

        return [sort_layer_by_avg_build_time(layer) for layer in vertices_layers]

    def is_vertex_runnable(self, vertex_id: str) -> bool:
        """Returns whether a vertex is runnable."""
        # Check if vertex is conditionally excluded (for conditional routing)
        if vertex_id in self.conditionally_excluded_vertices:
            return False
        vertex = self.get_vertex(vertex_id)
        is_active = vertex.is_active()
        is_loop = vertex.is_loop
        # A resume keeps the checkpoint's vertices_to_run, so a restored-built vertex stays eligible
        # and the backward predecessor walk can re-execute it (Chat Input then persists a duplicate
        # User message). Vertices the resume un-builds have built=False and stay eligible.
        if not is_loop and vertex.built and vertex_id in self.checkpoint_restored_built_ids:
            return False
        return self.run_manager.is_vertex_runnable(vertex_id, is_active=is_active, is_loop=is_loop)

    def build_run_map(self) -> None:
        """Builds the run map for the graph.

        This method is responsible for building the run map for the graph,
        which maps each node in the graph to its corresponding run function.
        """
        self.run_manager.build_run_map(predecessor_map=self.predecessor_map, vertices_to_run=self.vertices_to_run)

    def find_runnable_predecessors_for_successors(self, vertex_id: str) -> list[str]:
        """For each successor of the current vertex, find runnable predecessors if any.

        This checks the direct predecessors of each successor to identify any that are
        immediately runnable, expanding the search to ensure progress can be made.
        """
        runnable_vertices = []
        for successor_id in self.run_manager.run_map.get(vertex_id, []):
            runnable_vertices.extend(self.find_runnable_predecessors_for_successor(successor_id))

        return sorted(runnable_vertices)

    def find_runnable_predecessors_for_successor(self, vertex_id: str) -> list[str]:
        runnable_vertices = []
        visited = set()

        def find_runnable_predecessors(predecessor_id: str) -> None:
            if predecessor_id in visited:
                return
            visited.add(predecessor_id)

            if self.is_vertex_runnable(predecessor_id):
                runnable_vertices.append(predecessor_id)
            else:
                for pred_pred_id in self.run_manager.run_predecessors.get(predecessor_id, []):
                    find_runnable_predecessors(pred_pred_id)

        for predecessor_id in self.run_manager.run_predecessors.get(vertex_id, []):
            find_runnable_predecessors(predecessor_id)
        return runnable_vertices

    def remove_from_predecessors(self, vertex_id: str) -> None:
        self.run_manager.remove_from_predecessors(vertex_id)

    def remove_vertex_from_runnables(self, vertex_id: str) -> None:
        self.run_manager.remove_vertex_from_runnables(vertex_id)

    def get_top_level_vertices(self, vertices_ids):
        """Retrieves the top-level vertices from the given graph based on the provided vertex IDs.

        Args:
            vertices_ids (list): A list of vertex IDs.

        Returns:
            list: A list of top-level vertex IDs.

        """
        top_level_vertices = []
        for vertex_id in vertices_ids:
            vertex = self.get_vertex(vertex_id)
            if vertex.parent_is_top_level:
                top_level_vertices.append(vertex.parent_node_id)
            else:
                top_level_vertices.append(vertex_id)
        return top_level_vertices

    def build_in_degree(self, edges: list[CycleEdge]) -> dict[str, int]:
        in_degree: dict[str, int] = defaultdict(int)

        for edge in edges:
            # We don't need to count if a Component connects more than one
            # time to the same vertex.
            in_degree[edge.target_id] += 1
        for vertex in self.vertices:
            if vertex.id not in in_degree:
                in_degree[vertex.id] = 0
        return in_degree

    @contextlib.asynccontextmanager
    async def create_subgraph(self, vertex_ids: set[str]) -> AsyncIterator[Graph]:
        """Create an isolated subgraph containing only specified vertices.

        This creates a new Graph instance with only the vertices and edges
        that connect the specified vertices. The subgraph shares the same
        flow_id and user_id but gets its own context copy.

        Must be used as an async context manager to ensure proper cleanup
        of any pending trace tasks when the subgraph execution completes.

        Args:
            vertex_ids: Set of vertex IDs to include in the subgraph

        Yields:
            A new Graph instance containing only the specified vertices

        Example:
            async with graph.create_subgraph(vertex_ids) as subgraph:
                subgraph.prepare()
                async for result in subgraph.async_start():
                    process(result)
        """
        # Filter nodes to only include specified vertex IDs
        subgraph_nodes = [n for n in self._vertices if n["id"] in vertex_ids]

        # Filter edges to only include those connecting vertices in the subgraph
        subgraph_edges = [e for e in self._edges if e["source"] in vertex_ids and e["target"] in vertex_ids]

        # Create new graph instance with copied context
        subgraph = Graph(
            flow_id=self.flow_id,
            flow_name=f"{self.flow_name}_subgraph" if self.flow_name else "subgraph",
            user_id=self.user_id,
            context=dict(self.context) if self.context else None,
            authorized_legacy_flow_ids=self.authorized_legacy_flow_ids,
            authorized_extra_file_scopes=self.authorized_extra_file_scopes,
            snapshot_history_limit=self.snapshot_history_limit,
        )

        # Inherit parent's tracing context - subgraph is an extension of parent's execution
        subgraph._tracing_service = self._tracing_service
        subgraph._tracing_service_initialized = True
        subgraph._run_id = self._run_id
        subgraph.session_id = self.session_id
        subgraph.execution_principal = self.execution_principal
        subgraph._headless_filesystem_user_id = self._headless_filesystem_user_id
        # A subgraph extends the parent's run, so it inherits the ephemeral
        # (no-persist) decision too.
        subgraph.persist_messages = self.persist_messages
        # A loop iteration streams its events to the parent's caller, so it follows the
        # caller's error policy too.
        subgraph.expose_error_details = self.expose_error_details
        # Sub-flows and loop iterations run under the same end user as the parent, so
        # the identity carrier propagates down (memory scopes to the same end user).
        subgraph.end_user_id = self.end_user_id
        subgraph.source_flow_id = self.source_flow_id
        subgraph.runs_stored_flow = self.runs_stored_flow
        subgraph._is_subgraph = True
        # Loop iterations belong to the parent's run, so they share its restart budget and audit trail.
        subgraph.supervisor = self._active_supervisor()
        subgraph._supervisor_resolved = True

        # Add the filtered nodes and edges
        subgraph.add_nodes_and_edges(subgraph_nodes, subgraph_edges)

        yield subgraph

    @staticmethod
    def build_adjacency_maps(edges: list[CycleEdge]) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
        """Returns the adjacency maps for the graph."""
        predecessor_map: dict[str, list[str]] = defaultdict(list)
        successor_map: dict[str, list[str]] = defaultdict(list)
        for edge in edges:
            predecessor_map[edge.target_id].append(edge.source_id)
            successor_map[edge.source_id].append(edge.target_id)
        return predecessor_map, successor_map

    def __to_dict(self) -> dict[str, dict[str, list[str]]]:
        """Converts the graph to a dictionary."""
        result: dict = {}
        for vertex in self.vertices:
            vertex_id = vertex.id
            sucessors = [i.id for i in self.get_all_successors(vertex)]
            predecessors = [i.id for i in self.get_predecessors(vertex)]
            result |= {vertex_id: {"successors": sucessors, "predecessors": predecessors}}
        return result

    def raw_event_metrics(self, optional_fields: dict | None = None) -> dict:
        if optional_fields is None:
            optional_fields = {}
        import time

        return {"timestamp": time.time(), **optional_fields}

    def before_callback_event(self, *args, **kwargs) -> RunStartedEvent:  # noqa: ARG002
        metrics = {}
        if hasattr(self, "raw_event_metrics"):
            metrics = self.raw_event_metrics({"total_components": len(self.vertices)})
        return RunStartedEvent(run_id=self._run_id, thread_id=self.flow_id, raw_event=metrics)

    def after_callback_event(self, result: Any = None, *args, **kwargs) -> RunFinishedEvent:  # noqa: ARG002
        metrics = {}
        if hasattr(self, "raw_event_metrics"):
            metrics = self.raw_event_metrics({"total_components": len(self.vertices)})
        return RunFinishedEvent(run_id=self._run_id, thread_id=self.flow_id, result=None, raw_event=metrics)
