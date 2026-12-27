"""Runs graph steps under a restart policy."""

from __future__ import annotations

import asyncio
import inspect
import time
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from importlib import import_module
from typing import TYPE_CHECKING, Any

from lfx.graph.exceptions import GraphPausedException
from lfx.graph.supervisor.attempt import StepAttempt, running_attempt
from lfx.graph.supervisor.audit import AuditEvent, AuditRecord, AuditSink, LogAuditSink
from lfx.graph.supervisor.policy import (
    BoundedRestartPolicy,
    RestartDecision,
    StepFailure,
    StepStalledError,
    SupervisorPolicy,
)
from lfx.log.logger import logger
from lfx.utils.async_helpers import async_delegate_target

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable

    from lfx.graph.graph.base import Graph
    from lfx.graph.vertex.base import Vertex
    from lfx.services.settings.base import Settings

DEFAULT_RESTARTABLE_COMPONENTS = ("LanguageModelComponent", "EmbeddingModel")
_AUDIT_HISTORY_LIMIT = 1000


@dataclass(frozen=True)
class _RuntimeParams:
    """Inputs a caller set for this run, which the first attempt consumes."""

    raw_params: dict[str, Any]
    params: dict[str, Any]
    load_from_db_fields: list[str]


@dataclass(frozen=True)
class _StepCheckpoint:
    """The state an attempt can change, taken before it starts."""

    runtime_params: _RuntimeParams | None
    routing: tuple[Any, ...]

    @classmethod
    def take(cls, graph: Graph, vertex: Vertex) -> _StepCheckpoint:
        runtime_params = (
            _RuntimeParams(dict(vertex.raw_params), dict(vertex.params), list(vertex.load_from_db_fields))
            if vertex.updated_raw_params
            else None
        )
        return cls(runtime_params=runtime_params, routing=_routing_state(graph, vertex.id))

    def restore(self, vertex: Vertex) -> None:
        # Vertex.build resets results and rebuilds parameters from the flow, except when this flag
        # says a caller changed them. Those have to be put back, or the rebuild would lose them.
        vertex.updated_raw_params = self.runtime_params is not None
        if self.runtime_params is not None:
            vertex.raw_params = dict(self.runtime_params.raw_params)
            vertex.params = dict(self.runtime_params.params)
            vertex.load_from_db_fields = list(self.runtime_params.load_from_db_fields)
        # An output computed before the failure is cached on the component.
        reset_outputs = getattr(vertex.custom_component, "reset_all_output_values", None)
        if reset_outputs is not None:
            reset_outputs()


def _routing_state(graph: Graph, vertex_id: str) -> tuple[Any, ...]:
    """The branches this step stopped. Kept per source, so siblings running now don't show up."""
    return (
        frozenset(graph.branch_inactivation_sources.get(vertex_id, ())),
        frozenset(graph.conditional_exclusion_sources.get(vertex_id, ())),
        frozenset(graph.conditional_exclusion_outputs.get(vertex_id, ())),
    )


def _runs_in_thread(vertex: Vertex) -> bool:
    """Whether a selected output is a sync method, which runs in a thread that can't be cancelled."""
    component = vertex.custom_component
    get_outputs = getattr(component, "_get_outputs_to_process", None)
    if get_outputs is None:
        return True
    return any(
        async_delegate_target(component, output.method) is None
        and not inspect.iscoroutinefunction(getattr(component, output.method, None))
        for output in get_outputs()
        if output.method
    )


def _root_error_type(error: BaseException) -> str:
    while error.__cause__ is not None:
        error = error.__cause__
    return type(error).__name__


@dataclass
class RunSupervisor:
    """Watches the steps of one run and restarts the ones it is allowed to.

    ``restartable_components`` lists the component types that are safe to run twice. Every other
    step is only probed: its failure reaches the run unchanged and the step timeout doesn't apply.
    The list is checked before the policy, so a custom policy can't widen it.
    """

    policy: SupervisorPolicy = field(default_factory=BoundedRestartPolicy)
    restartable_components: Iterable[str] = DEFAULT_RESTARTABLE_COMPONENTS
    probe_interval_s: float = 15.0
    step_timeout_s: float | None = None
    sinks: tuple[AuditSink, ...] = field(default_factory=lambda: (LogAuditSink(),))
    history: deque[AuditRecord] = field(default_factory=lambda: deque(maxlen=_AUDIT_HISTORY_LIMIT), init=False)
    """The newest records of this run, for callers that hold the graph."""
    _run_id: str | None = field(default=None, init=False)
    _run_restarts: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        self.restartable_components = frozenset(self.restartable_components)

    async def run_step(self, graph: Graph, vertex: Vertex, build: Callable[[], Awaitable[Any]]) -> None:
        """Await ``build()``, and run it again for as long as the policy asks for it."""
        run_id = graph._run_id  # noqa: SLF001 - the property raises when a caller builds without a run
        if run_id != self._run_id:
            self._run_id = run_id
            self._run_restarts = 0
            self.history.clear()

        component_type = str(vertex.data.get("type") or vertex.base_name)
        restartable = component_type in self.restartable_components
        attempt_number = 1

        async def audit(event: AuditEvent, started: float, **details: Any) -> None:
            await self._write(
                AuditRecord(
                    event=event,
                    run_id=run_id,
                    flow_id=str(graph.flow_id) if graph.flow_id else None,
                    vertex_id=vertex.id,
                    component_type=component_type,
                    attempt=attempt_number,
                    elapsed_s=round(time.monotonic() - started, 3),
                    **details,
                )
            )

        while True:
            checkpoint = _StepCheckpoint.take(graph, vertex)

            def decide(
                attempt: StepAttempt, error: Exception, checkpoint=checkpoint, restarts=attempt_number - 1
            ) -> RestartDecision:
                refusal = self._refusal(graph, attempt, error, checkpoint, restartable=restartable)
                if refusal is not None:
                    return RestartDecision(restart=False, reason=refusal)
                failure = StepFailure(
                    vertex_id=vertex.id,
                    component_type=component_type,
                    error=error,
                    step_restarts=restarts,
                    run_restarts=self._run_restarts,
                )
                try:
                    decision = self.policy.decide(failure)
                except Exception:  # noqa: BLE001 - a broken policy must not hide the step's own error
                    logger.exception("Run supervisor: restart policy failed")
                    return RestartDecision(restart=False, reason="restart policy failed")
                if decision.restart:
                    # Counted here, before anything awaits, so parallel steps can't overspend the run budget.
                    self._run_restarts += 1
                return decision

            attempt = StepAttempt(vertex, decide)
            started = time.monotonic()
            try:
                async with self._probing(lambda started=started: audit(AuditEvent.PROBE, started)):
                    with running_attempt(attempt):
                        await self._build_within_timeout(vertex, build, self.step_timeout_s if restartable else None)
            except GraphPausedException:
                raise
            except Exception as error:
                decision = attempt.decision_for(error)
                error_type = _root_error_type(error)
                await audit(AuditEvent.FAILED, started, error_type=error_type)
                if not decision.restart:
                    await audit(AuditEvent.GAVE_UP, started, error_type=error_type, reason=decision.reason)
                    raise
                checkpoint.restore(vertex)
                await audit(AuditEvent.ROLLED_BACK, started)
                await asyncio.sleep(decision.delay_s)
                attempt_number += 1
                await audit(AuditEvent.RESTARTED, started, reason=decision.reason, delay_s=decision.delay_s)
            else:
                if attempt_number > 1:
                    await audit(AuditEvent.RECOVERED, started)
                return

    @staticmethod
    def _refusal(
        graph: Graph, attempt: StepAttempt, error: Exception, checkpoint: _StepCheckpoint, *, restartable: bool
    ) -> str | None:
        """Why this attempt must not be repeated whatever the policy says, or None."""
        if not restartable:
            return "component type is not restartable"
        if attempt.sent_message:
            return "step already sent a message"
        if _routing_state(graph, attempt.vertex.id) != checkpoint.routing:
            return "step already changed the run's routing"
        if isinstance(error, StepStalledError) and _runs_in_thread(attempt.vertex):
            return "stalled step may still be running in a thread"
        return None

    @staticmethod
    async def _build_within_timeout(
        vertex: Vertex, build: Callable[[], Awaitable[Any]], timeout_s: float | None
    ) -> None:
        deadline = asyncio.timeout(timeout_s)
        try:
            async with deadline:
                await build()
        except TimeoutError as error:
            # The component can raise TimeoutError itself; only ours means the step stalled.
            if timeout_s is not None and deadline.expired():
                raise StepStalledError(vertex.id, timeout_s) from error
            raise

    @asynccontextmanager
    async def _probing(self, probe: Callable[[], Awaitable[None]]) -> AsyncGenerator[None]:
        async def probe_forever() -> None:
            while True:
                await asyncio.sleep(self.probe_interval_s)
                await probe()

        # The build stays in the caller's task, so context variables it sets are kept as without a supervisor.
        task = asyncio.create_task(probe_forever(), name="run-supervisor-probe")
        try:
            yield
        finally:
            task.cancel()

    async def _write(self, record: AuditRecord) -> None:
        self.history.append(record)
        for sink in self.sinks:
            try:
                await sink.write(record)
            except Exception:  # noqa: BLE001 - losing an audit record must not lose the run
                await logger.aexception("Run supervisor: audit sink failed")


def _load_policy(path: str) -> SupervisorPolicy:
    """Create the policy a ``package.module:factory`` path names. The factory takes no arguments."""
    module_name, separator, attribute = path.partition(":")
    if not separator or not module_name or not attribute:
        msg = f"run_supervisor_policy must look like 'package.module:factory', got {path!r}"
        raise ValueError(msg)
    policy = getattr(import_module(module_name), attribute)()
    if not callable(getattr(policy, "decide", None)):
        msg = f"run_supervisor_policy {path!r} has no decide() method"
        raise TypeError(msg)
    return policy


def supervisor_from_settings(settings: Settings) -> RunSupervisor | None:
    """Build the supervisor a deployment configured, or None when it is off."""
    # Embedders pass their own settings objects, which may not have this field.
    if getattr(settings, "run_supervisor_enabled", False) is not True:
        return None
    policy = (
        _load_policy(settings.run_supervisor_policy)
        if settings.run_supervisor_policy
        else BoundedRestartPolicy(
            max_restarts_per_step=settings.run_supervisor_max_restarts_per_step,
            max_restarts_per_run=settings.run_supervisor_max_restarts_per_run,
            backoff_s=settings.run_supervisor_backoff_s,
            max_backoff_s=settings.run_supervisor_max_backoff_s,
        )
    )
    return RunSupervisor(
        policy=policy,
        restartable_components=settings.run_supervisor_restartable_components,
        probe_interval_s=settings.run_supervisor_probe_interval_s,
        step_timeout_s=settings.run_supervisor_step_timeout_s,
    )
