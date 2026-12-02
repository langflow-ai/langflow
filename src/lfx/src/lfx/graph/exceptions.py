"""Graph-level control-flow exceptions."""

from __future__ import annotations

from typing import Any

NESTED_HITL_UNSUPPORTED = (
    "This flow uses Human-in-the-Loop (a Human Input node or a tool that requires approval) and cannot "
    "run as a nested flow (Run Flow / Sub Flow / flow-as-tool), because a nested run cannot pause for "
    "a decision. Move the approval to the parent flow."
)
LOOP_BODY_HITL_UNSUPPORTED = (
    "A Human Input node or a tool that requires approval cannot ask for a decision inside a loop, because a "
    "loop iteration cannot pause. Move the approval out of the loop body."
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
