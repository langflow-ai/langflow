"""Graph-level control-flow exceptions."""

from __future__ import annotations

from typing import Any

NESTED_HITL_UNSUPPORTED = (
    "This flow uses Human-in-the-Loop (a Human Input node or a tool that requires approval) and cannot "
    "run as a nested flow here (Sub Flow, flow-as-tool, or a flow in a harness candidate), because such a "
    "nested run cannot pause for a decision. Move the approval to the parent flow."
)
NESTED_HITL_PARENT_CANNOT_PAUSE = (
    "This flow uses Human-in-the-Loop (a Human Input node or a tool that requires approval) and runs as a "
    "nested flow (Run Flow) inside a run that cannot pause for a decision. Run the parent flow in background "
    "mode with the resumable workflows API, or with --human-input in a terminal."
)
LOOP_BODY_HITL_UNSUPPORTED = (
    "A Human Input node or a tool that requires approval cannot ask for a decision inside a loop body. Only the "
    "vertex that feeds a While Loop back can, when the run can pause, and a flow that it runs (Run Flow) cannot. "
    "Move the approval out of the loop body."
)
PAUSING_VERTEX_HITL_UNSUPPORTED = (
    "This flow runs nested in a run that can pause for the decision of only one of its steps. A Human Input node or "
    "an approval in any other step cannot ask for one. Move that approval out of this flow."
)
PAUSE_CONFLICT = (
    "Two steps in this run asked for a decision at the same time, and only one can wait. "
    "Connect them so they run one after the other."
)


class PauseGuidanceError(ValueError):
    """A run cannot wait for a decision a step asked for. User guidance: wrappers surface it verbatim."""


class NestedHITLUnsupportedError(PauseGuidanceError):
    """The step asking for a decision runs where nothing can suspend it."""


class PauseConflictError(PauseGuidanceError):
    """Two steps asked for a human decision at once."""


class GraphPausedException(Exception):  # noqa: N818
    """Raised when a run suspends at a safe boundary after persisting a checkpoint.

    This is control flow, not a failure: callers must let it propagate unwrapped
    past generic error handlers so the run is finalized as suspended, never failed.
    """

    def __init__(self, checkpoint_id: str, reason: str, data: dict[str, Any] | None = None) -> None:
        self.checkpoint_id = checkpoint_id
        self.reason = reason
        self.data = data or {}
        super().__init__(f"Graph paused ({reason}); checkpoint {checkpoint_id}")
