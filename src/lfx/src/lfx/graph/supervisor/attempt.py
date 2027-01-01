"""The attempt the current task is running, visible to the component inside it.

A component reports its own failure to the user before the error reaches the graph. It asks
here first, so a failure that is about to be restarted is not shown as final.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from lfx.graph.supervisor.policy import RestartDecision
    from lfx.graph.vertex.base import Vertex


class StepAttempt:
    """One try at building a vertex. The restart decision is made once and then kept."""

    def __init__(self, vertex: Vertex, decide: Callable[[StepAttempt, Exception], RestartDecision]) -> None:
        self.vertex = vertex
        self.sent_message = False
        """True once the component sent a chat message, which a restart would send twice."""
        self.executor_backed_model = False
        """True once this attempt invoked a model whose async call falls back to an executor."""
        self._decide = decide
        self._decision: RestartDecision | None = None

    def decision_for(self, error: Exception) -> RestartDecision:
        if self._decision is None:
            self._decision = self._decide(self, error)
        return self._decision


_current_attempt: ContextVar[StepAttempt | None] = ContextVar("lfx_supervised_attempt", default=None)


@contextmanager
def running_attempt(attempt: StepAttempt) -> Generator[None]:
    token = _current_attempt.set(attempt)
    try:
        yield
    finally:
        _current_attempt.reset(token)


def _attempt_of(vertex: Vertex | None) -> StepAttempt | None:
    attempt = _current_attempt.get()
    # A component can run others inside itself, such as an agent's tools. Only the step's own
    # component speaks for the step.
    return attempt if attempt is not None and vertex is not None and attempt.vertex is vertex else None


def restart_is_pending(vertex: Vertex | None, error: Exception) -> bool:
    """Whether the supervisor will run ``vertex`` again after ``error``."""
    attempt = _attempt_of(vertex)
    return attempt is not None and attempt.decision_for(error).restart


def note_message_sent(vertex: Vertex | None) -> None:
    attempt = _attempt_of(vertex)
    if attempt is not None:
        attempt.sent_message = True


def note_executor_backed_model(vertex: Vertex | None) -> None:
    """Record that cancelling this attempt may leave a model call running in an executor."""
    attempt = _attempt_of(vertex)
    if attempt is not None:
        attempt.executor_backed_model = True
