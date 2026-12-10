"""Read what one component received and returned in one run.

The native tracer writes one span per component build, keyed by the run ID. This module
finds a component's spans in a run and prepares them for display:

- ``inspect_value`` walks a recorded value and returns a copy with redaction, truncation,
  and depth annotations beside it, so a payload can never be mistaken for a marker.
- ``list_flow_runs`` returns lightweight run rows for a flow, newest first.
- ``get_component_run_record`` returns one component's executions in one run.

Callers authorize the flow first. These functions only read rows that belong to it.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from lfx.schema.validators import ensure_utc
from pydantic import BaseModel, Field
from sqlmodel import and_, col, or_, select

from langflow.services.database.models.traces.model import SpanStatus, SpanTable, TraceTable
from langflow.services.database.models.transactions.model import _is_sensitive_key
from langflow.services.database.models.trigger.model import Trigger, TriggerEvent
from langflow.services.tracing.native import (
    COMPONENT_EXECUTION_ATTRIBUTE,
    COMPONENT_ID_ATTRIBUTE,
    COMPONENT_LOGS_KEY,
    COMPONENT_OUTPUT_NAMES_ATTRIBUTE,
)
from langflow.services.tracing.span_sorting import resolve_span_uuid

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from sqlmodel.ext.asyncio.session import AsyncSession

    from langflow.services.database.models.flow.model import Flow

# Mask strings that earlier layers write in place of a secret: the component layer
# (``**********``), the tracing service (``*****``), transactions (``***REDACTED***``), and
# trigger provider adapters (``[REDACTED]``). A string equal to one of them becomes a
# ``redacted`` annotation so the mask text is never shown as if it were data.
REDACTION_MARKERS: frozenset[str] = frozenset({"**********", "*****", "***REDACTED***", "[REDACTED]"})

# Deeper values are replaced by an ``unserializable`` annotation.
MAX_VALUE_DEPTH = 32

# Spans without a start time sort first within the same execution number.
_UTC_MIN = datetime.min.replace(tzinfo=timezone.utc)

AnnotationKind = Literal["redacted", "truncated", "unserializable"]
RecordState = Literal["recorded", "not_executed", "run_not_found"]
ResolvedBy = Literal["attribute", "derived_span_id"]


class ValueAnnotation(BaseModel):
    """A note about the value at ``path``: object keys are strings, array indexes are numbers."""

    path: list[str | int]
    kind: AnnotationKind
    # Characters for text, items for arrays. Set only for ``truncated``.
    original_length: int | None = None


class InspectedValue(BaseModel):
    """A recorded value prepared for display, with its annotations beside it."""

    value: Any = None
    annotations: list[ValueAnnotation] = Field(default_factory=list)


class ComponentExecution(BaseModel):
    """One build of a component in a run. Loops and cycles build a component more than once."""

    execution: int
    status: SpanStatus
    started_at: datetime | None
    ended_at: datetime | None
    latency_ms: int
    # The recorded error text, walked like the other values. ``value`` is null when the build
    # did not fail.
    error: InspectedValue
    inputs: InspectedValue
    outputs: InspectedValue
    # False when the run ended before this build reported a result.
    outputs_recorded: bool
    logs: InspectedValue


class RunInfo(BaseModel):
    status: SpanStatus
    started_at: datetime | None
    ended_at: datetime | None


class ComponentRunRecord(BaseModel):
    """One component's record in one run.

    ``state`` is ``recorded`` when the component has at least one execution, ``not_executed`` when
    the run exists but the component has no span in it, and ``run_not_found`` when no trace exists
    for the run yet. A run's trace is written when the run ends, so a client may retry
    ``run_not_found`` for a short time after a run finishes.
    """

    run_id: UUID
    flow_id: UUID
    component_id: str
    run: RunInfo | None
    state: RecordState
    resolved_by: ResolvedBy | None = None
    # How many builds the component has in the run. ``executions`` holds all of them, or only the
    # one the caller asked for.
    execution_count: int = 0
    executions: list[ComponentExecution] = Field(default_factory=list)


class RunSummary(BaseModel):
    """A run of a flow without its payloads."""

    run_id: UUID
    status: SpanStatus
    started_at: datetime | None
    ended_at: datetime | None
    latency_ms: int
    session_id: str | None
    # Vertex IDs of the components that have a span in the run.
    component_ids: list[str]
    # Set when a trigger event started this run.
    trigger_event_id: UUID | None = None


class RunListResponse(BaseModel):
    runs: list[RunSummary]
    # Pass as ``before`` and ``before_run_id`` to fetch the next page. Both are None on the last page.
    next_before: datetime | None = None
    next_before_run_id: UUID | None = None


class RunNotInFlowError(LookupError):
    """The run exists but belongs to a different flow than the one the caller can read."""


class _ValueWalker:
    """Copy a recorded JSON value, collecting annotations instead of writing markers into it."""

    def __init__(self, *, max_text_length: int | None, max_items_length: int | None, max_depth: int) -> None:
        self.max_text_length = max_text_length
        self.max_items_length = max_items_length
        self.max_depth = max_depth
        self.annotations: list[ValueAnnotation] = []

    def _note(self, path: list[str | int], kind: AnnotationKind, original_length: int | None = None) -> None:
        self.annotations.append(ValueAnnotation(path=list(path), kind=kind, original_length=original_length))

    def walk(self, value: Any, path: list[str | int]) -> Any:
        if len(path) > self.max_depth:
            self._note(path, "unserializable")
            return None
        if isinstance(value, dict):
            result: dict[str, Any] = {}
            for raw_key, item in value.items():
                key = str(raw_key)
                child_path = [*path, key]
                # A read-side floor for spans recorded before component masking: the same key
                # rules transactions apply. Every value under such a key is withheld.
                if _is_sensitive_key(key):
                    self._note(child_path, "redacted")
                    result[key] = None
                else:
                    result[key] = self.walk(item, child_path)
            return result
        if isinstance(value, list | tuple):
            items = list(value)
            if self.max_items_length is not None and len(items) > self.max_items_length:
                self._note(path, "truncated", len(items))
                items = items[: self.max_items_length]
            return [self.walk(item, [*path, index]) for index, item in enumerate(items)]
        if isinstance(value, str):
            if value in REDACTION_MARKERS:
                self._note(path, "redacted")
                return None
            if self.max_text_length is not None and len(value) > self.max_text_length:
                self._note(path, "truncated", len(value))
                return value[: self.max_text_length]
            return value
        if value is None or isinstance(value, bool | int | float):
            return value
        # Stored records are JSON, so this only guards against an unexpected type.
        self._note(path, "unserializable")
        return None


def inspect_value(
    value: Any,
    *,
    max_text_length: int | None,
    max_items_length: int | None,
    max_depth: int = MAX_VALUE_DEPTH,
) -> InspectedValue:
    """Prepare a recorded value for display without changing the stored record.

    - Values under credential-like keys (the transactions key rules) become ``null`` with a
      ``redacted`` annotation.
    - Strings equal to a known mask (``REDACTION_MARKERS``) become ``null`` with a ``redacted``
      annotation.
    - Strings longer than ``max_text_length`` and arrays longer than ``max_items_length`` are cut,
      with a ``truncated`` annotation that carries the original length.
    - Values nested deeper than ``max_depth`` become ``null`` with an ``unserializable`` annotation.

    Empty values (``""``, ``[]``, ``{}``, ``0``, ``false``, ``null``) are returned unchanged.
    """
    walker = _ValueWalker(max_text_length=max_text_length, max_items_length=max_items_length, max_depth=max_depth)
    inspected = walker.walk(value, [])
    return InspectedValue(value=inspected, annotations=walker.annotations)


def _utc(timestamp: datetime | None) -> datetime | None:
    return ensure_utc(timestamp) if timestamp is not None else None


def _flow_node_ids(flow: Flow) -> list[str]:
    nodes = (flow.data or {}).get("nodes") or []
    return [node["id"] for node in nodes if isinstance(node, dict) and isinstance(node.get("id"), str)]


def _span_component_ids(
    trace_id: UUID,
    spans: Iterable[tuple[UUID, dict[str, Any] | None]],
    node_ids: Sequence[str],
) -> list[str]:
    """Vertex IDs with a span in the run.

    Spans recorded since component identity was added carry it as an attribute. Older spans are
    matched by the deterministic span ID of each node currently in the flow.
    """
    found: set[str] = set()
    span_ids: set[UUID] = set()
    for span_id, attributes in spans:
        span_ids.add(span_id)
        component_id = (attributes or {}).get(COMPONENT_ID_ATTRIBUTE)
        if isinstance(component_id, str):
            found.add(component_id)
    found.update(node_id for node_id in node_ids if resolve_span_uuid(node_id, trace_id) in span_ids)
    return sorted(found)


async def list_flow_runs(
    session: AsyncSession,
    *,
    flow: Flow,
    limit: int,
    before: datetime | None = None,
    before_run_id: UUID | None = None,
) -> RunListResponse:
    """Return the flow's runs newest first, ``limit`` at a time, starting before ``before``.

    Runs are ordered by start time, then by run ID. With ``before_run_id``, the page continues
    after that run, so runs that share the boundary start time are not skipped. With ``before``
    alone, every run that started at exactly ``before`` is left out.
    """
    stmt = select(TraceTable).where(col(TraceTable.flow_id) == flow.id)
    if before is not None:
        before_utc = ensure_utc(before)
        if before_run_id is None:
            stmt = stmt.where(col(TraceTable.start_time) < before_utc)
        else:
            stmt = stmt.where(
                or_(
                    col(TraceTable.start_time) < before_utc,
                    and_(col(TraceTable.start_time) == before_utc, col(TraceTable.id) < before_run_id),
                )
            )
    stmt = stmt.order_by(col(TraceTable.start_time).desc(), col(TraceTable.id).desc()).limit(limit + 1)
    traces = list((await session.exec(stmt)).all())
    has_more = len(traces) > limit
    traces = traces[:limit]
    if not traces:
        return RunListResponse(runs=[])

    trace_ids = [trace.id for trace in traces]
    # Component spans are roots; LangChain spans hang under them and carry no component identity.
    span_rows = (
        await session.exec(
            select(col(SpanTable.trace_id), col(SpanTable.id), col(SpanTable.attributes)).where(
                col(SpanTable.trace_id).in_(trace_ids),
                col(SpanTable.parent_span_id).is_(None),
            )
        )
    ).all()
    spans_by_trace: dict[UUID, list[tuple[UUID, dict[str, Any] | None]]] = {}
    for trace_id, span_id, attributes in span_rows:
        spans_by_trace.setdefault(trace_id, []).append((span_id, attributes))

    # Through the flow's own triggers: trigger events are indexed by trigger, not by job.
    event_rows = (
        await session.exec(
            select(col(TriggerEvent.job_id), col(TriggerEvent.id))
            .join(Trigger, col(Trigger.id) == col(TriggerEvent.trigger_id))
            .where(col(Trigger.flow_id) == flow.id, col(TriggerEvent.job_id).in_(trace_ids))
            .order_by(col(TriggerEvent.created_at).asc())
        )
    ).all()
    trigger_event_by_run: dict[UUID, UUID] = {}
    for job_id, event_id in event_rows:
        if job_id is not None:
            trigger_event_by_run.setdefault(job_id, event_id)

    node_ids = _flow_node_ids(flow)
    runs = [
        RunSummary(
            run_id=trace.id,
            status=trace.status or SpanStatus.UNSET,
            started_at=_utc(trace.start_time),
            ended_at=_utc(trace.end_time),
            latency_ms=trace.total_latency_ms,
            session_id=trace.session_id,
            component_ids=_span_component_ids(trace.id, spans_by_trace.get(trace.id, []), node_ids),
            trigger_event_id=trigger_event_by_run.get(trace.id),
        )
        for trace in traces
    ]
    if not has_more:
        return RunListResponse(runs=runs)
    return RunListResponse(runs=runs, next_before=runs[-1].started_at, next_before_run_id=runs[-1].run_id)


def _match_component_spans(
    run_id: UUID,
    component_id: str,
    spans: Sequence[tuple[UUID, dict[str, Any] | None]],
) -> dict[UUID, tuple[int, ResolvedBy]]:
    """Map each span of ``component_id`` in the run to its execution number and how it was found.

    A span with component identity is matched by its attribute. A span recorded before the
    attribute existed is matched by its deterministic ID: the tracer stores build ``n`` of a
    vertex under ``uuid5(namespace, f"{run_id}-{vertex_id}")`` for the first build and
    ``f"{run_id}-{vertex_id}#{n}"`` after that. Display names are never used; they collide.
    """
    # A component cannot have more builds than the run has root spans.
    derived = {
        resolve_span_uuid(component_id if build == 1 else f"{component_id}#{build}", run_id): build
        for build in range(1, len(spans) + 1)
    }
    matched: dict[UUID, tuple[int, ResolvedBy]] = {}
    for span_id, raw_attributes in spans:
        attributes = raw_attributes or {}
        if COMPONENT_ID_ATTRIBUTE in attributes:
            if attributes[COMPONENT_ID_ATTRIBUTE] == component_id:
                execution = attributes.get(COMPONENT_EXECUTION_ATTRIBUTE)
                if not isinstance(execution, int) or isinstance(execution, bool):
                    execution = derived.get(span_id, 1)
                matched[span_id] = (execution, "attribute")
        elif span_id in derived:
            matched[span_id] = (derived[span_id], "derived_span_id")
    return matched


def _split_outputs(span: SpanTable) -> tuple[dict[str, Any] | None, Any]:
    """Separate a component's outputs from the error and logs merged into the same stored blob.

    Returns ``(outputs, logs)``. ``outputs`` is None when the build never reported a result.
    """
    attributes = span.attributes or {}
    output_names = attributes.get(COMPONENT_OUTPUT_NAMES_ATTRIBUTE)
    merged = span.outputs
    if merged is None and not isinstance(output_names, list):
        return None, []
    merged = merged or {}
    if isinstance(output_names, list):
        names = [name for name in output_names if isinstance(name, str)]
        outputs = {name: merged[name] for name in names if name in merged}
        # The tracer stores a component's logs under ``COMPONENT_LOGS_KEY`` when an output is
        # named ``logs``, and never writes the error over an output named ``error``.
        logs = merged.get(COMPONENT_LOGS_KEY if "logs" in names else "logs", [])
        return outputs, logs
    # Recorded before output names existed. ``error`` is the merged error only when the span
    # failed; otherwise it can only be an output of that name.
    reserved = {"logs", "error"} if span.error else {"logs"}
    outputs = {key: value for key, value in merged.items() if key not in reserved}
    return outputs, merged.get("logs", [])


def _execution(
    span: SpanTable,
    execution: int,
    *,
    max_text_length: int | None,
    max_items_length: int | None,
    withheld_error_message: str | None,
) -> ComponentExecution:
    def inspect(value: Any) -> InspectedValue:
        return inspect_value(value, max_text_length=max_text_length, max_items_length=max_items_length)

    outputs, logs = _split_outputs(span)
    # Exception text is stored as raised, so it can quote request URLs or the values a
    # validator rejected. It gets the same mask and length rules as every other value.
    if span.error is not None and withheld_error_message is not None:
        error = InspectedValue(value=withheld_error_message)
    else:
        error = inspect(span.error)
    return ComponentExecution(
        execution=execution,
        status=span.status or SpanStatus.UNSET,
        started_at=_utc(span.start_time),
        ended_at=_utc(span.end_time),
        latency_ms=span.latency_ms,
        error=error,
        inputs=inspect(span.inputs),
        outputs=inspect(outputs) if outputs is not None else InspectedValue(),
        outputs_recorded=outputs is not None,
        logs=inspect(logs),
    )


async def get_component_run_record(
    session: AsyncSession,
    *,
    flow: Flow,
    run_id: UUID,
    component_id: str,
    max_text_length: int | None,
    max_items_length: int | None,
    withheld_error_message: str | None,
    execution: int | None = None,
) -> ComponentRunRecord:
    """Return ``component_id``'s executions in run ``run_id`` of ``flow``.

    ``withheld_error_message`` replaces the text of every recorded error when set. Callers set it
    for a reader who does not own the flow, the way build streams hide error details from them.

    ``execution`` loads only that build, counting from 1, so a client can page through a looped
    component one build at a time. ``execution_count`` always reports how many builds there are.

    Raises:
        RunNotInFlowError: The run belongs to another flow. A run ID never reads through a
            flow it does not belong to.
    """
    trace = await session.get(TraceTable, run_id)
    if trace is None:
        return ComponentRunRecord(
            run_id=run_id, flow_id=flow.id, component_id=component_id, run=None, state="run_not_found"
        )
    if trace.flow_id != flow.id:
        raise RunNotInFlowError(run_id)

    run = RunInfo(
        status=trace.status or SpanStatus.UNSET,
        started_at=_utc(trace.start_time),
        ended_at=_utc(trace.end_time),
    )
    root_spans = (
        await session.exec(
            select(col(SpanTable.id), col(SpanTable.attributes)).where(
                col(SpanTable.trace_id) == run_id,
                col(SpanTable.parent_span_id).is_(None),
            )
        )
    ).all()
    matched = _match_component_spans(run_id, component_id, [(span_id, attrs) for span_id, attrs in root_spans])
    if not matched:
        return ComponentRunRecord(
            run_id=run_id, flow_id=flow.id, component_id=component_id, run=run, state="not_executed"
        )

    # Payloads are the heavy part of a span, so only the selected builds are loaded.
    selected = [span_id for span_id, (number, _) in matched.items() if execution is None or number == execution]
    spans = (await session.exec(select(SpanTable).where(col(SpanTable.id).in_(selected)))).all() if selected else []
    ordered = sorted(spans, key=lambda span: (matched[span.id][0], _utc(span.start_time) or _UTC_MIN))
    resolved_by: ResolvedBy = (
        "attribute" if all(how == "attribute" for _, how in matched.values()) else "derived_span_id"
    )
    return ComponentRunRecord(
        run_id=run_id,
        flow_id=flow.id,
        component_id=component_id,
        run=run,
        state="recorded",
        resolved_by=resolved_by,
        execution_count=len(matched),
        executions=[
            _execution(
                span,
                matched[span.id][0],
                max_text_length=max_text_length,
                max_items_length=max_items_length,
                withheld_error_message=withheld_error_message,
            )
            for span in ordered
        ],
    )
