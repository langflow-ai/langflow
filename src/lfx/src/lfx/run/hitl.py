"""Interactive human-in-the-loop driver for CLI runs (CLI HITL).

``lfx run`` streams via ``Graph.async_start``, which does not honor the pause seam
(``check_and_handle_pause`` runs only inside ``Graph.process``). When a flow contains
a pausing node (e.g. HumanInput) and the CLI is interactive, this driver runs the
graph via ``process()`` in a loop: each pause surfaces the request to a decision
provider (a terminal prompt on the CLI, a scripted callable in tests), injects the
chosen decision into the resumed graph, and continues until the run completes.

Checkpoints stay in-process (``InMemoryCheckpointStore``): the CLI has no durable job
store, so a paused CLI run lives only as long as the process. The restore + inject +
un-build sequence mirrors what ``build.py``'s background resume branch performs.
"""

from __future__ import annotations

import inspect
import sys
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from lfx.graph.checkpoint.request_ids import (  # noqa: F401 - their import path for run-level callers
    nested_request_prefix,
    request_id_targets_vertex,
)
from lfx.graph.checkpoint.resume import resume_graph_with_decision
from lfx.graph.checkpoint.store import CheckpointStore, InMemoryCheckpointStore
from lfx.graph.exceptions import (
    NESTED_HITL_UNSUPPORTED,
    PAUSING_VERTEX_HITL_UNSUPPORTED,
    GraphPausedException,
    NestedHITLUnsupportedError,
)
from lfx.graph.graph.schema import VertexBuildResult
from lfx.run._defaults import apply_run_defaults

if TYPE_CHECKING:
    from lfx.graph.graph.base import Graph

DecisionProvider = Callable[[dict[str, Any]], "dict[str, Any] | Awaitable[dict[str, Any]]"]

# A provider that never resolves a pause would loop forever; bound it.
_MAX_PAUSES = 100

# Sentinel action for a late answer when no fallback is configured: it matches no
# branch, so ``HumanInput.route_branch`` stops every branch and the flow takes no path.
EXPIRED_ACTION = "__expired__"


def reroute_decision_on_timeout(pending: dict | None, decision: dict) -> dict:
    """Reroute a late HITL decision once the pause timed out.

    Lazy timeout (no background watchdog): when the human responds we compare now against
    ``paused_at + timeout_seconds``. If it elapsed, the late answer must not take the path
    the human picked: it is rerouted to the fallback branch when the node defined one, or
    to an expired sentinel (no branch taken) otherwise. A timely answer is kept unchanged.
    """
    pending = pending or {}
    timeout_s = max(0, pending.get("timeout_seconds") or 0)
    fallback = pending.get("fallback_action")
    paused_at = pending.get("paused_at")
    if not (timeout_s and paused_at):
        return decision
    try:
        paused_dt = datetime.fromisoformat(paused_at)
        if paused_dt.tzinfo is None:
            paused_dt = paused_dt.replace(tzinfo=timezone.utc)
        elapsed = (datetime.now(timezone.utc) - paused_dt).total_seconds()
    except (TypeError, ValueError):
        return decision
    if elapsed > timeout_s:
        return {**(decision or {}), "action_id": fallback or EXPIRED_ACTION}
    return decision


async def run_graph_with_human_input(
    graph: Graph,
    *,
    decision_provider: DecisionProvider,
    input_value: str | None = None,
    event_manager: Any = None,
    fallback_to_env_vars: bool = False,
    store: CheckpointStore | None = None,
    start_component_id: str | None = None,
) -> list[VertexBuildResult]:
    """Drive a graph through pauses, asking ``decision_provider`` at each one.

    Returns the per-vertex results of the completed run (same shape ``async_start``
    yields) so the existing CLI output extractors work unchanged.
    """
    from lfx.schema.schema import INPUT_FIELD_NAME

    store = store or InMemoryCheckpointStore()
    graph.checkpointing_enabled = True
    graph.checkpoint_store = store
    # process() (used so resume honors restored state) takes no inputs argument, so
    # apply the chat input to the input vertices up front, as Graph.arun does.
    if input_value is not None:
        graph._set_inputs([], {INPUT_FIELD_NAME: input_value}, "chat")  # noqa: SLF001

    pauses = 0
    while True:
        try:
            # Inside the loop on purpose: each pass between pauses is its own unit of work for the
            # operator, so a run that pauses twice shows as three spans rather than one long one.
            with graph.flow_execution_span():
                await graph.process(
                    fallback_to_env_vars=fallback_to_env_vars,
                    event_manager=event_manager,
                    start_component_id=start_component_id,
                )
        except GraphPausedException as exc:
            pauses += 1
            if pauses > _MAX_PAUSES:
                raise
            request = exc.data or {}
            decision = decision_provider(request)
            if inspect.isawaitable(decision):
                decision = await decision
            checkpoint = await store.load(exc.checkpoint_id) or await store.load_by_run_id(graph.run_id)
            if checkpoint is None:
                msg = "Paused run has no recoverable checkpoint; cannot resume."
                raise RuntimeError(msg) from exc
            decision = reroute_decision_on_timeout(request, decision)
            graph = resume_graph_with_decision(checkpoint, store, request.get("request_id"), decision)
            # Checkpoints preserve identity provenance, but the CLI must restore
            # its principal without replacing the user whose files the run uses.
            apply_run_defaults(graph, session_id=graph.session_id or None, user_id=None, overwrite_user_id=False)
            continue
        break

    return _collect_results(graph)


def terminal_decision_provider(request: dict[str, Any]) -> dict[str, Any]:
    """Interactive CLI provider: print the prompt + options, read the human's pick.

    Prints to stderr (stdout is captured for the structured result) and reads a 1-based
    option number from stdin. Returns ``{"action_id", "values": {}}``. An empty/invalid
    entry defaults to the first option.
    """
    prompt = request.get("prompt") or "Human input required"
    options = request.get("options") or []
    sys.stderr.write(f"\n⏸  {prompt}\n")
    for index, option in enumerate(options, start=1):
        label = option.get("label") or option.get("action_id")
        sys.stderr.write(f"  {index}. {label}\n")
    sys.stderr.write("Choose an option [1]: ")
    sys.stderr.flush()
    raw = sys.stdin.readline().strip()
    choice = 0
    if raw.isdigit() and 1 <= int(raw) <= len(options):
        choice = int(raw) - 1
    action_id = options[choice].get("action_id") if options else raw
    return {"action_id": action_id, "values": {}}


def flow_has_pausing_node(graph: Graph) -> bool:
    """True when the graph contains a node that can request a human-input pause."""
    pausing_types = {"HumanInput"}
    return any(
        (getattr(vertex, "data", None) or {}).get("type") in pausing_types for vertex in graph.vertices
    ) or flow_has_blocking_pausing_node(graph)


def flow_has_blocking_pausing_node(graph: Graph) -> bool:
    """True when a non-pausable run of this graph would need to pause."""
    return any(_is_blocking_pausing_node(graph, vertex) for vertex in graph.vertices)


def _is_blocking_pausing_node(graph: Graph, vertex) -> bool:
    """Whether a non-pausable run would need ``vertex`` to pause.

    Mirrors the v1 API guard's two HITL shapes: a Human Input wired to a downstream consumer
    (an isolated one skips at runtime, so it is not blocking), or an agent tool carrying a
    non-empty ``approval_actions``.
    """
    data = getattr(vertex, "data", None) or {}
    if data.get("type") == "HumanInput" and graph.successor_map.get(vertex.id):
        return True
    template = ((data.get("node") or {}).get("template")) or {}
    if data.get("type") == "Agent":
        permission = (template.get("permission_binding") or {}).get("value")
        if (template.get("tool_policy") or {}).get("value") == "ask" or (
            permission is not None and str(permission).strip() not in {"", "null", "{}"}
        ):
            return True
    rows = (template.get("tools_metadata") or {}).get("value")
    return isinstance(rows, list) and any(isinstance(row, dict) and row.get("approval_actions") for row in rows)


def raise_if_nested_hitl_unsupported(graph: Graph) -> None:
    """Reject a nested run of a pausing flow with a clear error instead of a silent non-pause.

    It refuses before the run starts when a blocking node's decision would not reach the parent (``Graph.can_pause``).
    """
    if any(_is_blocking_pausing_node(graph, v) and not graph.can_pause(v.id) for v in graph.vertices):
        text = NESTED_HITL_UNSUPPORTED if graph.pausing_vertex_id is None else PAUSING_VERTEX_HITL_UNSUPPORTED
        raise NestedHITLUnsupportedError(text)


def _collect_results(graph: Graph) -> list[VertexBuildResult]:
    """Rebuild the per-vertex result list from a processed graph's built vertices."""
    built = {vertex.id: vertex for vertex in graph.vertices if vertex.built}
    successors = {vertex_id: sorted(built.keys() & vertex.successors_ids) for vertex_id, vertex in built.items()}
    remaining = dict.fromkeys(built, 0)
    for children in successors.values():
        for child_id in children:
            remaining[child_id] += 1

    # Each build appends its newly runnable successors to the CLI queue. Two branches can
    # reach the same depth through different predecessors and still enqueue in different batches.
    queue = deque(sorted(built.keys() & graph.first_layer))
    queued = set(queue)
    ordered_ids: list[str] = []
    while queue:
        vertex_id = queue.popleft()
        ordered_ids.append(vertex_id)
        for child_id in successors[vertex_id]:
            remaining[child_id] -= 1
            if remaining[child_id] == 0 and child_id not in queued:
                queue.append(child_id)
                queued.add(child_id)

    # Keep the layer order when cycles or runtime activation prevent a full traversal.
    if len(ordered_ids) < len(built):
        layers = [graph.first_layer, *graph.vertices_layers]
        depth = {vertex_id: index for index, layer in enumerate(layers) for vertex_id in layer}
        ordered_ids = sorted(built, key=lambda v: (depth.get(v, len(layers)), v))

    results: list[VertexBuildResult] = []
    for vertex_id in ordered_ids:
        vertex = built[vertex_id]
        if vertex.result is None:
            continue
        results.append(
            VertexBuildResult(
                result_dict=vertex.result,
                params="",
                valid=True,
                artifacts=vertex.artifacts,
                vertex=vertex,
            )
        )
    return results
