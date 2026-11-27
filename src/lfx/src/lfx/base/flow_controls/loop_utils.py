"""Utility functions for loop component execution."""

from collections import deque
from contextlib import aclosing
from typing import TYPE_CHECKING

from lfx.execution import aget_default_coordinator
from lfx.schema.data import Data

if TYPE_CHECKING:
    from lfx.graph.graph.base import Graph
    from lfx.graph.vertex.base import Vertex


class LoopIterationPaused(Exception):  # noqa: N818
    """The iteration's pausing vertex asked for a decision, so the iteration stopped there.

    ``pause`` is the request (``reason`` and ``data``). ``results`` is what the iteration built, ending with the
    pausing vertex, whose build finished with every output: a vertex asks with ``request_pause`` and still returns.
    """

    def __init__(self, pause: dict, results: list) -> None:
        self.pause = pause
        self.results = results
        super().__init__("A loop iteration is waiting for a decision.")


def get_loop_body_vertices(
    vertex: "Vertex",
    graph: "Graph",
    get_incoming_edge_by_target_param_fn,
    loop_output_name: str = "item",
    feedback_input_name: str | None = None,
) -> set[str]:
    """Get all vertex IDs that are part of the loop body.

    Uses BFS to traverse from the loop's output to the vertex
    that feeds back to the loop's input, then includes all
    predecessors of vertices in the loop body.

    Args:
        vertex: The loop component's vertex
        graph: The graph containing the loop
        get_incoming_edge_by_target_param_fn: Function to get incoming edge by target param
        loop_output_name: Name of the output that starts the loop body
            (default: "item" for Loop, use "loop" for WhileLoop)
        feedback_input_name: Name of the input that receives feedback
            (default: same as loop_output_name)

    Returns:
        Set of vertex IDs that form the loop body
    """
    if feedback_input_name is None:
        feedback_input_name = loop_output_name

    # Find where the loop body starts (edges from loop output)
    start_edges = [e for e in vertex.outgoing_edges if e.source_handle.name == loop_output_name]
    if not start_edges:
        return set()

    # Find where it ends (vertex feeding back to loop input)
    end_vertex_id = get_incoming_edge_by_target_param_fn(feedback_input_name)
    if not end_vertex_id:
        return set()

    # BFS from start vertices, collecting all vertices until end_vertex
    loop_body = set()
    queue = deque([e.target_id for e in start_edges])
    visited = set()

    while queue:
        current = queue.popleft()
        if current in visited:
            continue
        visited.add(current)
        loop_body.add(current)

        # Don't traverse beyond the end vertex
        if current == end_vertex_id:
            continue

        # Add successors
        for successor_id in graph.successor_map.get(current, []):
            if successor_id not in visited:
                queue.append(successor_id)

    # Now recursively include all predecessors of vertices in the loop body
    # This ensures we include all dependencies like LLM models
    # We need to find predecessors by looking at successor_map in reverse
    def add_all_predecessors(vertex_id: str, visited_predecessors: set[str]) -> None:
        """Recursively add all predecessors of a vertex."""
        # Find predecessors by checking which vertices have this vertex as a successor
        for potential_pred_id, successors in graph.successor_map.items():
            if (
                vertex_id in successors
                and potential_pred_id != vertex.id
                and potential_pred_id not in visited_predecessors
            ):
                visited_predecessors.add(potential_pred_id)
                loop_body.add(potential_pred_id)
                # Recursively add predecessors of this predecessor
                add_all_predecessors(potential_pred_id, visited_predecessors)

    # Track visited predecessors to avoid infinite loops
    visited_predecessors: set[str] = set()

    # Add all predecessors for each vertex in the loop body
    for body_vertex_id in list(loop_body):  # Use list() to avoid modifying set during iteration
        add_all_predecessors(body_vertex_id, visited_predecessors)

    return loop_body


def get_loop_body_start_vertex(vertex: "Vertex", loop_output_name: str = "item") -> str | None:
    """Get the first vertex in the loop body (connected to loop's output).

    Args:
        vertex: The loop component's vertex
        loop_output_name: Name of the output that starts the loop body
            (default: "item" for Loop, use "loop" for WhileLoop)

    Returns:
        The vertex ID of the first vertex in the loop body, or None if not found
    """
    start_edges = [e for e in vertex.outgoing_edges if e.source_handle.name == loop_output_name]
    if start_edges:
        return start_edges[0].target_id
    return None


def get_loop_body_start_edge(vertex: "Vertex", loop_output_name: str = "item"):
    """Get the edge connecting loop's output to the first vertex in loop body.

    Args:
        vertex: The loop component's vertex
        loop_output_name: Name of the output that starts the loop body
            (default: "item" for Loop, use "loop" for WhileLoop)

    Returns:
        The edge object, or None if not found
    """
    start_edges = [e for e in vertex.outgoing_edges if e.source_handle.name == loop_output_name]
    if start_edges:
        return start_edges[0]
    return None


def extract_loop_output(results: list, end_vertex_id: str | None) -> Data:
    """Extract the output from subgraph execution results.

    Args:
        results: List of VertexBuildResult objects from subgraph execution
        end_vertex_id: The vertex ID that feeds back to the item input (end of loop body)

    Returns:
        Data object containing the loop iteration output
    """
    if not results:
        return Data(text="")

    if not end_vertex_id:
        return Data(text="")

    # Find the result for the end vertex
    for result in results:
        if hasattr(result, "vertex") and result.vertex.id == end_vertex_id and hasattr(result, "result_dict"):
            result_dict = result.result_dict
            if result_dict.outputs:
                # Get first output value
                first_output = next(iter(result_dict.outputs.values()))
                # Handle both dict (from model_dump()) and object formats
                message = None
                if isinstance(first_output, dict) and "message" in first_output:
                    message = first_output["message"]
                elif hasattr(first_output, "message"):
                    message = first_output.message

                if message is not None:
                    # If message is a dict, wrap it in a Data object
                    if isinstance(message, dict):
                        return Data(data=message)
                    # If it's already a Data object, return it directly
                    if isinstance(message, Data):
                        return message
                    # For other types, wrap in Data with text
                    return Data(text=str(message))

    return Data(text="")


def validate_data_input(data) -> list[Data]:
    """Validate and normalize data input to a list of Data objects.

    Args:
        data: Input data (DataFrame, Data, or list of Data)

    Returns:
        List of Data objects

    Raises:
        TypeError: If data is not a valid type
    """
    from lfx.schema.dataframe import DataFrame

    if isinstance(data, DataFrame):
        return data.to_data_list()
    if isinstance(data, Data):
        return [data]
    if isinstance(data, list) and all(isinstance(item, Data) for item in data):
        return data
    msg = f"Data input must be a DataFrame, Data object, or list of Data objects, got {type(data)}"
    raise TypeError(msg)


def resolve_item_injections(
    graph: "Graph",
    loop_body_vertex_ids: set[str],
    start_vertex_id: str | None,
    start_edge,
) -> tuple[list[tuple[str, str]], dict[tuple[str, str], list[str | None]]]:
    """Find where each iteration's item is injected.

    A loop output can fan out to several branches, so every edge that shares ``start_edge``'s source
    output is a target. Returns the ``(vertex id, field)`` targets, plus, for a target field that also
    takes other body vertices (a list input), its sources in edge order with ``None`` for the item.
    """
    injections: list[tuple[str, str]] = []
    list_sources: dict[tuple[str, str], list[str | None]] = {}
    if not (start_vertex_id and start_edge):
        return injections, list_sources
    loop_vertex = graph.get_vertex(start_edge.source_id)
    for edge in loop_vertex.outgoing_edges:
        if edge.source_handle.name != start_edge.source_handle.name:
            continue
        if not hasattr(edge.target_handle, "field_name"):
            msg = f"Edge target_handle missing field_name attribute for loop item injection: {edge}"
            raise ValueError(msg)
        injections.append((edge.target_id, edge.target_handle.field_name))
    for target_id, target_param in injections:
        sources: list[str | None] = []
        for edge in graph.get_vertex(target_id).incoming_edges:
            if getattr(edge.target_handle, "field_name", None) != target_param:
                continue
            if edge.source_id == loop_vertex.id and edge.source_handle.name == start_edge.source_handle.name:
                sources.append(None)
            elif edge.source_id in loop_body_vertex_ids:
                sources.append(edge.source_id)
        if len(sources) > 1:
            list_sources[(target_id, target_param)] = sources
    return injections, list_sources


async def run_loop_iteration(
    graph: "Graph",
    item,
    loop_body_vertex_ids: set[str],
    injections: list[tuple[str, str]],
    list_sources: dict[tuple[str, str], list[str | None]],
    event_manager=None,
    *,
    user_id: str | None = None,
    pausing_vertex: str | None = None,
    decisions: dict | None = None,
) -> list:
    """Run the loop body once on ``item`` in a fresh subgraph and return its build results.

    This is the one place a loop body runs. Loop calls it once per item and While Loop once per
    iteration, so both fan the item out to every branch, run under the caller's ``user_id`` and go
    through the coordinator the same way.

    ``pausing_vertex`` is the iteration graph's ``pausing_vertex_id`` (``Graph.can_pause``), for a caller that carries
    that vertex's decision to its own graph (While Loop, for its feedback vertex). The iteration starts with
    ``decisions`` and stops as soon as that vertex asks.

    Raises:
        RuntimeError: A body vertex failed to build.
        LoopIterationPaused: ``pausing_vertex`` asked for a decision.
    """
    # Create fresh subgraph for each iteration. This gives clean vertex/edge state
    # while sharing context between iterations (intentional for loop state).
    # Using async context manager ensures proper cleanup of trace tasks on exit.
    async with graph.create_subgraph(loop_body_vertex_ids) as iteration_subgraph:
        iteration_subgraph.pausing_vertex_id = pausing_vertex
        if decisions:
            iteration_subgraph.human_input_decisions = dict(decisions)
        # Inject current item into vertex data BEFORE preparing the subgraph.
        # This ensures components have data during build/validation.
        for vertex_data in iteration_subgraph._vertices:  # noqa: SLF001
            for target_id, target_param in injections:
                if vertex_data.get("id") == target_id and "data" in vertex_data and "node" in vertex_data["data"]:
                    template = vertex_data["data"]["node"].get("template", {})
                    if target_param in template:
                        template[target_param]["value"] = item

        # Prepare the subgraph - components will be built with the injected data
        iteration_subgraph.prepare()

        # CRITICAL: Also set the value in the vertex's raw_params
        # Fields with type="other" (like HandleInput) are skipped during field param processing
        # They normally get values from edges, but we filtered out the Loop->Parser edge
        # So we must inject the value directly into raw_params
        # Preserve the other sources when the item feeds a list input.
        for target_id, target_param in injections:
            sources = list_sources.get((target_id, target_param))
            value = (
                item
                if sources is None
                else [item if source_id is None else iteration_subgraph.get_vertex(source_id) for source_id in sources]
            )
            iteration_subgraph.get_vertex(target_id).update_raw_params({target_param: value}, overwrite=True)

        # Execute subgraph and collect results
        # Pass event_manager so UI receives events from subgraph execution
        results = []
        # aclosing guarantees the stream is finalized even when we raise mid-iteration
        # on an invalid result, so the underlying subgraph generator's cleanup runs.
        coordinator = await aget_default_coordinator()
        async with aclosing(
            coordinator.stream(iteration_subgraph, user_id=user_id, event_manager=event_manager)
        ) as stream:
            async for result in stream:
                results.append(result)
                # Stop all on error (as per design decision)
                if hasattr(result, "valid") and not result.valid:
                    msg = f"Error in loop iteration: {result}"
                    raise RuntimeError(msg)
                if iteration_subgraph.pause_requested:
                    raise LoopIterationPaused(iteration_subgraph.pause_info or {}, results)
        return results


async def execute_loop_body(
    graph: "Graph",
    data_list: list[Data],
    loop_body_vertex_ids: set[str],
    start_vertex_id: str | None,
    start_edge,
    end_vertex_id: str | None,
    event_manager=None,
    *,
    user_id: str | None = None,
) -> list[Data]:
    """Execute loop body for each data item.

    Runs ``run_loop_iteration`` once per item and collects the output of the body's end vertex.

    Args:
        graph: The graph containing the loop
        data_list: List of Data objects to iterate over
        loop_body_vertex_ids: Set of vertex IDs that form the loop body
        start_vertex_id: The vertex ID of the first vertex in the loop body. Only checked for presence;
            injection targets come from every edge sharing start_edge's source output
        start_edge: One edge out of the loop's item output. Its source vertex and output name are used
            to find every edge from that output, so all fan-out branches receive the item
        end_vertex_id: The vertex ID that feeds back to the loop's item input
        event_manager: Optional event manager to pass to subgraph execution for UI events
        user_id: The caller executing the Loop component and its body.

    Returns:
        List of Data objects containing results from each iteration
    """
    if not loop_body_vertex_ids:
        return []

    injections, list_sources = resolve_item_injections(graph, loop_body_vertex_ids, start_vertex_id, start_edge)
    aggregated_results = []
    for item in data_list:
        results = await run_loop_iteration(
            graph,
            item,
            loop_body_vertex_ids,
            injections,
            list_sources,
            event_manager,
            user_id=user_id,
        )
        aggregated_results.append(extract_loop_output(results, end_vertex_id))
    return aggregated_results
