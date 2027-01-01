"""Runs graph steps under a restart policy."""

from __future__ import annotations

import asyncio
import copy
import inspect
import numbers
import time
from collections import deque
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import date, timedelta
from datetime import time as datetime_time
from decimal import Decimal
from enum import Enum
from importlib import import_module
from pathlib import PurePath
from typing import TYPE_CHECKING, Any
from uuid import UUID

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
_SNAPSHOT_REFUSAL = "runtime inputs cannot be restored safely"


class _UnsafeSnapshotError(ValueError):
    """A runtime input cannot be copied or restored faithfully."""


def _clone_schema_model(model: Any, memo: dict[int, Any], *, allow_opaque: bool = True) -> Any:
    try:
        clone = copy.copy(model)
    except Exception as exc:
        raise _UnsafeSnapshotError from exc
    memo[id(model)] = clone
    for key, attr in model.__dict__.items():
        if not key.startswith("__"):
            clone.__dict__[key] = _clone_runtime_value(attr, memo, allow_opaque=allow_opaque)
    extra = getattr(model, "__pydantic_extra__", None)
    if extra is not None:
        clone.__pydantic_extra__ = _clone_runtime_value(extra, memo, allow_opaque=allow_opaque)
    fields_set = getattr(model, "__pydantic_fields_set__", None)
    if isinstance(fields_set, set):
        clone.__pydantic_fields_set__ = set(fields_set)
    return clone


def _is_immutable_scalar(value: Any) -> bool:
    return isinstance(
        value,
        type(None)
        | bool
        | int
        | float
        | complex
        | str
        | bytes
        | numbers.Number
        | date
        | datetime_time
        | timedelta
        | Decimal
        | Enum
        | PurePath
        | UUID,
    )


def _clone_table(value: Any, memo: dict[int, Any]) -> Any:
    import pandas as pd

    try:
        clone_table = value.copy(deep=True)
    except Exception as exc:
        raise _UnsafeSnapshotError from exc
    memo[id(value)] = clone_table
    try:
        for position in range(len(clone_table.columns)):
            column = clone_table.iloc[:, position]
            if column.dtype != object:
                continue
            cells = list(column)
            cloned_cells = [
                cell if cell is pd.NA or cell is pd.NaT else _clone_runtime_value(cell, memo, allow_opaque=False)
                for cell in cells
            ]
            if any(cloned is not original for cloned, original in zip(cloned_cells, cells, strict=True)):
                clone_table.isetitem(position, pd.Series(cloned_cells, index=clone_table.index, dtype=object))
    except _UnsafeSnapshotError:
        raise
    except Exception as exc:
        raise _UnsafeSnapshotError from exc
    return clone_table


def _clone_runtime_value(value: Any, memo: dict[int, Any], *, allow_opaque: bool = True) -> Any:
    """Copy mutable data inputs, but keep live graph references and opaque runtime objects."""
    if _is_immutable_scalar(value):
        return value
    object_id = id(value)
    if object_id in memo:
        return memo[object_id]
    if isinstance(value, Iterator | AsyncIterator):
        raise _UnsafeSnapshotError
    from pydantic import BaseModel

    from lfx.schema.data import JSON
    from lfx.schema.dataframe import Table
    from lfx.schema.message import Message

    if isinstance(value, dict):
        clone_dict: dict[Any, Any] = {}
        memo[object_id] = clone_dict
        for key, item in value.items():
            clone_dict[_clone_runtime_value(key, memo, allow_opaque=allow_opaque)] = _clone_runtime_value(
                item, memo, allow_opaque=allow_opaque
            )
        return clone_dict
    if isinstance(value, list):
        clone_list: list[Any] = []
        memo[object_id] = clone_list
        clone_list.extend(_clone_runtime_value(item, memo, allow_opaque=allow_opaque) for item in value)
        return clone_list
    if isinstance(value, tuple):
        clone_tuple = tuple(_clone_runtime_value(item, memo, allow_opaque=allow_opaque) for item in value)
        memo[object_id] = clone_tuple
        return clone_tuple
    if isinstance(value, set):
        clone_set: set[Any] = set()
        memo[object_id] = clone_set
        for item in value:
            clone_set.add(_clone_runtime_value(item, memo, allow_opaque=allow_opaque))
        return clone_set
    if isinstance(value, frozenset):
        clone_frozen = frozenset(_clone_runtime_value(item, memo, allow_opaque=allow_opaque) for item in value)
        memo[object_id] = clone_frozen
        return clone_frozen
    if isinstance(value, bytearray):
        clone_bytes = bytearray(value)
        memo[object_id] = clone_bytes
        return clone_bytes
    if isinstance(value, Message | JSON):
        return _clone_schema_model(value, memo, allow_opaque=allow_opaque)
    if isinstance(value, Table):
        return _clone_table(value, memo)
    if isinstance(value, BaseModel) and type(value).__module__.startswith("lfx.schema"):
        return _clone_schema_model(value, memo, allow_opaque=allow_opaque)
    if not allow_opaque:
        # Unknown objects inside a table cell may be mutable and alias the failed attempt.
        raise _UnsafeSnapshotError
    # Vertices, components, clients and other live resources are references, not data to copy.
    return value


def _clone_mapping(values: dict[str, Any], memo: dict[int, Any] | None = None) -> dict[str, Any]:
    memo = {} if memo is None else memo
    return {key: _clone_runtime_value(value, memo) for key, value in values.items()}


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
    unsafe_reason: str | None = None

    @classmethod
    def take(cls, graph: Graph, vertex: Vertex) -> _StepCheckpoint:
        runtime_params = None
        unsafe_reason = None
        if vertex.updated_raw_params:
            try:
                memo: dict[int, Any] = {}
                runtime_params = _RuntimeParams(
                    _clone_mapping(vertex.raw_params, memo),
                    _clone_mapping(vertex.params, memo),
                    list(vertex.load_from_db_fields),
                )
            except Exception:  # noqa: BLE001 - an unsafe snapshot refuses restart instead of failing the step
                unsafe_reason = _SNAPSHOT_REFUSAL
        return cls(
            runtime_params=runtime_params,
            routing=_routing_state(graph, vertex.id),
            unsafe_reason=unsafe_reason,
        )

    def restore(self, vertex: Vertex) -> None:
        if self.unsafe_reason is not None:
            raise _UnsafeSnapshotError
        # Vertex.build resets results and rebuilds parameters from the flow, except when this flag
        # says a caller changed them. Those have to be put back, or the rebuild would lose them.
        vertex.updated_raw_params = self.runtime_params is not None
        if self.runtime_params is not None:
            # Each checkpoint is restored once, so the saved snapshot can become the new live state.
            vertex.raw_params = self.runtime_params.raw_params
            vertex.params = self.runtime_params.params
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
    seen = {id(error)}
    while error.__cause__ is not None and id(error.__cause__) not in seen:
        error = error.__cause__
        seen.add(id(error))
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
                if decision.restart:
                    # A component can change guards while unwinding (for example send a message in a
                    # finally block). Check them again without charging another restart.
                    refusal = self._refusal(graph, attempt, error, checkpoint, restartable=restartable)
                    if refusal is not None:
                        decision = RestartDecision(restart=False, reason=refusal)
                if not decision.restart:
                    await audit(AuditEvent.GAVE_UP, started, error_type=error_type, reason=decision.reason)
                    raise
                restore_failed = False
                try:
                    checkpoint.restore(vertex)
                except Exception:  # noqa: BLE001 - refuse a restart whose checkpoint cannot be put back
                    restore_failed = True
                if restore_failed:
                    await audit(
                        AuditEvent.GAVE_UP,
                        started,
                        error_type=error_type,
                        reason=_SNAPSHOT_REFUSAL,
                    )
                    # Bare raise keeps the step error's original cause, context and traceback.
                    raise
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
        if checkpoint.unsafe_reason is not None:
            return checkpoint.unsafe_reason
        if isinstance(error, StepStalledError) and _runs_in_thread(attempt.vertex):
            return "stalled step may still be running in a thread"
        if isinstance(error, StepStalledError) and attempt.executor_backed_model:
            return "stalled model call may still be running in an executor"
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
