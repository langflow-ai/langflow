"""Restart policies: decide whether a failed step runs again."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

import httpx

if TYPE_CHECKING:
    from collections.abc import Iterator

_TRANSIENT_STATUS_CODES = frozenset({408, 425, 429, 500, 502, 503, 504, 529})
# Subclasses of httpx.TransportError that describe a bad request, not a bad network.
_PERMANENT_TRANSPORT_ERRORS = (httpx.UnsupportedProtocol, httpx.LocalProtocolError)


class StepStalledError(TimeoutError):
    """A supervised step ran longer than the step timeout and was cancelled."""

    def __init__(self, vertex_id: str, timeout_s: float) -> None:
        self.vertex_id = vertex_id
        self.timeout_s = timeout_s
        super().__init__(f"Step {vertex_id} did not finish within {timeout_s:g}s and was stopped")


@dataclass(frozen=True)
class StepFailure:
    """What a policy knows about a failed attempt."""

    vertex_id: str
    component_type: str
    error: Exception
    step_restarts: int
    """Restarts this step already used in this build."""
    run_restarts: int
    """Restarts all steps already used in this run."""


@dataclass(frozen=True)
class RestartDecision:
    restart: bool
    reason: str
    delay_s: float = 0.0


class SupervisorPolicy(Protocol):
    """Decides what happens after a failure. Called synchronously, so it must not block."""

    def decide(self, failure: StepFailure) -> RestartDecision: ...


def _cause_chain(error: BaseException) -> Iterator[BaseException]:
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__


def _status_code(error: BaseException) -> int | None:
    status = getattr(error, "status_code", None)
    if status is None:
        status = getattr(getattr(error, "response", None), "status_code", None)
    return status if isinstance(status, int) else None


def is_transient_error(error: BaseException) -> bool:
    """Whether the failure can go away by itself: a timeout, a dropped connection, a busy server.

    Components wrap provider errors, so the explicit cause chain is searched. An HTTP status is
    the server's own answer and settles the question: a 401 is permanent however it arrived.
    """
    for link in _cause_chain(error):
        status = _status_code(link)
        if status is not None:
            return status in _TRANSIENT_STATUS_CODES
        if isinstance(link, _PERMANENT_TRANSPORT_ERRORS):
            return False
        if isinstance(link, (TimeoutError, ConnectionError, httpx.TransportError)):
            return True
    return False


@dataclass(frozen=True)
class BoundedRestartPolicy:
    """Restart transient failures with exponential backoff, within a step and a run budget."""

    max_restarts_per_step: int = 2
    max_restarts_per_run: int = 10
    backoff_s: float = 1.0
    max_backoff_s: float = 30.0

    def decide(self, failure: StepFailure) -> RestartDecision:
        if not is_transient_error(failure.error):
            return RestartDecision(restart=False, reason="error is not transient")
        if failure.step_restarts >= self.max_restarts_per_step:
            return RestartDecision(restart=False, reason="step restart budget is used up")
        if failure.run_restarts >= self.max_restarts_per_run:
            return RestartDecision(restart=False, reason="run restart budget is used up")
        # The exponent is capped so a large step budget cannot overflow the float.
        delay_s = min(self.backoff_s * 2 ** min(failure.step_restarts, 32), self.max_backoff_s)
        return RestartDecision(restart=True, reason="error is transient", delay_s=delay_s)
