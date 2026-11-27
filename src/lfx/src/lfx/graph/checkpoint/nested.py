"""Pause and resume for a flow that runs inside another flow's component (Run Flow).

A child run that pauses stores its checkpoint in the parent's ``child_checkpoints`` and pauses the
parent under a nested request id (``nested_request_prefix`` plus the child's own id). The
parent's checkpoint is the only durable copy. On resume, the nested id un-builds the component, which
builds its child graph again and runs it here: the saved state goes back onto that graph, with the
decision, so the child picks up where it paused.

``lift_pause`` and ``decisions_under`` are that prefix protocol, for any component that carries a child's
pause to its own graph (While Loop carries its iteration's).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, TypeVar

from lfx.base.tools.constants import TOOL_OUTPUT_NAME
from lfx.graph.checkpoint.builder import flow_payload
from lfx.graph.checkpoint.request_ids import nested_request_prefix
from lfx.graph.checkpoint.resume import apply_checkpoint, inject_decision
from lfx.graph.checkpoint.store import InMemoryCheckpointStore
from lfx.graph.exceptions import (
    LOOP_BODY_HITL_UNSUPPORTED,
    NESTED_HITL_PARENT_CANNOT_PAUSE,
    NESTED_HITL_UNSUPPORTED,
    PAUSING_VERTEX_HITL_UNSUPPORTED,
    GraphPausedException,
    NestedHITLUnsupportedError,
    PauseGuidanceError,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from lfx.custom import Component
    from lfx.graph.checkpoint.schema import GraphCheckpoint
    from lfx.graph.graph.base import Graph

T = TypeVar("T")


class NestedRunPaused(Exception):  # noqa: N818
    """The child paused: its checkpoint is stored on the parent and the parent's pause is requested.

    ``request`` is the request the parent pauses with.
    """

    def __init__(self, request: dict) -> None:
        self.request = request
        super().__init__("A nested run is waiting for a decision.")


class NestedFlowChangedError(PauseGuidanceError):
    """The child flow changed while the run waited, so its saved state no longer fits."""


def _pause_refusal(component: Component) -> str | None:
    """Why a pause of ``component``'s child cannot suspend the parent, as guidance for the user, or None when it can."""
    vertex = component._vertex  # noqa: SLF001
    parent = vertex.graph if vertex is not None else None
    # A tool call cannot pause: the Agent would get an empty result and never see the decision. Restore cannot
    # look a child up in a harness candidate's definitions yet. Neither pauses whatever the parent run is.
    if (
        vertex is None
        or parent is None
        or component._current_output == TOOL_OUTPUT_NAME  # noqa: SLF001
        or parent.runtime_candidate is not None
    ):
        return NESTED_HITL_UNSUPPORTED
    # A loop iteration keeps no child's state: a While Loop keeps only what its feedback vertex fed back when it asked.
    if parent._is_subgraph:  # noqa: SLF001
        return LOOP_BODY_HITL_UNSUPPORTED
    # A run that carries the decision of only one of its steps (Graph.can_pause) carries no other step's.
    if not parent.can_pause(vertex.id) and parent.pausing_vertex_id is not None:
        return PAUSING_VERTEX_HITL_UNSUPPORTED
    if not parent.checkpointing_enabled:
        return NESTED_HITL_PARENT_CANNOT_PAUSE
    return None


def pausable_parent(component: Component) -> Graph | None:
    """The graph a pause of ``component``'s child suspends, or None when ``_pause_refusal`` refuses it."""
    return None if _pause_refusal(component) is not None else component.graph


def _paused_with(saved: GraphCheckpoint) -> tuple[str, dict]:
    """The reason and request ``saved`` paused with. A checkpoint saved by a pause always keeps both."""
    context = saved.pause_context or {}
    return context["reason"], context["data"]


def lift_pause(parent: Graph, prefix: str, saved: GraphCheckpoint) -> dict:
    """Pause ``parent`` with the request ``saved`` paused on, under ``prefix``, and keep ``saved`` under ``prefix``.

    The parent's checkpoint then holds the child's state, and the decision comes back under the same prefix.
    Returns the request the parent pauses with.
    """
    reason, data = _paused_with(saved)
    request = {**data, "request_id": prefix + data["request_id"]}
    parent.request_pause(reason=reason, data=request)
    parent.child_checkpoints[prefix] = saved
    return request


def decisions_under(parent: Graph, prefix: str) -> dict[str, dict]:
    """The decisions injected into ``parent`` under ``prefix``, by the child's own request id."""
    return {key[len(prefix) :]: value for key, value in parent.human_input_decisions.items() if key.startswith(prefix)}


def _restore(graph: Graph, saved: GraphCheckpoint, request_id: str, decision: dict) -> None:
    if flow_payload(graph) != saved.flow_payload:
        msg = (
            f"The flow '{graph.flow_name or graph.flow_id}' changed while this run waited for a decision, "
            "so the run cannot continue. Start a new run."
        )
        raise NestedFlowChangedError(msg)
    apply_checkpoint(graph, saved)
    inject_decision(graph, request_id, decision)


async def run_nested(
    component: Component, graph: Graph, run: Callable[[], Awaitable[T]], *, pausing_vertex: str | None = None
) -> T:
    """Run ``graph``, the child of ``component``, with ``run``, and pause the parent when the child pauses.

    Raises NestedRunPaused once the child's checkpoint is stored on the parent. When the parent cannot
    pause, the child runs with checkpointing off, so ``run_flow`` refuses a flow that would need to
    (NestedHITLUnsupportedError), with guidance on why the parent cannot pause, or on why a step other than
    ``pausing_vertex`` cannot ask under any parent. ``pausing_vertex`` is the child's ``pausing_vertex_id``
    (``Graph.can_pause``).
    """
    if (refusal := _pause_refusal(component)) is not None:
        try:
            return await run()
        except NestedHITLUnsupportedError as exc:
            from lfx.run.hitl import _is_blocking_pausing_node

            # run_flow refuses only once it has authorized the target flow, so the guidance replaces its refusal. With
            # checkpointing on, the child still refuses a step other than ``pausing_vertex``, so when the parent lacks
            # only checkpointing, that step gets that refusal, not a way to run the parent.
            if (
                refusal == NESTED_HITL_PARENT_CANNOT_PAUSE
                and pausing_vertex is not None
                and any(_is_blocking_pausing_node(graph, v) and v.id != pausing_vertex for v in graph.vertices)
            ):
                refusal = PAUSING_VERTEX_HITL_UNSUPPORTED
            raise NestedHITLUnsupportedError(refusal) from exc
    parent: Graph = component.graph
    prefix = nested_request_prefix(component.get_id(), parent.run_id)
    if (saved := parent.child_checkpoints.get(prefix)) is not None:
        request_id = _paused_with(saved)[1]["request_id"]
        _restore(graph, saved, request_id, decisions_under(parent, prefix)[request_id])
    # A private capture store: the parent's checkpoint, not this one, is what gets persisted.
    store = InMemoryCheckpointStore()
    graph.checkpointing_enabled = True
    graph.pausing_vertex_id = pausing_vertex
    graph.checkpoint_store = store
    graph.job_id = parent.job_id
    try:
        result = await run()
    except GraphPausedException as exc:
        raise NestedRunPaused(lift_pause(parent, prefix, await store.load(exc.checkpoint_id))) from None  # ty: ignore[invalid-argument-type]  # the child saved it as it paused
    parent.child_checkpoints.pop(prefix, None)
    return result
