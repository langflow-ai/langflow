"""Native tracer for storing execution traces in the database.

This module provides a tracer that stores component-level and LangChain-level
execution traces directly in Langflow's database, enabling the Trace View
without requiring external services like LangSmith or LangFuse.
"""

from __future__ import annotations

import asyncio
import os
from collections import OrderedDict
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid5

from lfx.log.logger import logger
from typing_extensions import override

from langflow.serialization.serialization import serialize
from langflow.services.database.models.traces.model import SpanStatus, SpanType
from langflow.services.tracing.base import BaseTracer
from langflow.services.tracing.span_sorting import (
    LANGFLOW_SPAN_NAMESPACE,
    leave_out_repeated_messages,
    resolve_span_uuid,
    resolve_span_uuids,
    topological_sort_spans,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from langchain_classic.callbacks.base import BaseCallbackHandler
    from lfx.graph.vertex.base import Vertex

    from langflow.services.tracing.schema import Log

TYPE_MAP = {
    "chain": SpanType.CHAIN,
    "llm": SpanType.LLM,
    "tool": SpanType.TOOL,
    "retriever": SpanType.RETRIEVER,
    "embedding": SpanType.EMBEDDING,
    "parser": SpanType.PARSER,
    "agent": SpanType.AGENT,
}

# Component identity on component spans. The run inspector reads these to find one component's
# record in a run. They stay clear of the ``gen_ai.*`` keys that token rollups read.
COMPONENT_ID_ATTRIBUTE = "langflow.component.id"
COMPONENT_EXECUTION_ATTRIBUTE = "langflow.component.execution"
# The result keys, written when the component ends, so a reader can tell an output named ``error``
# or ``logs`` from the error and logs merged into the same ``outputs`` blob.
COMPONENT_OUTPUT_NAMES_ATTRIBUTE = "langflow.component.output_names"
# Where a component span's logs go in the ``outputs`` blob when the component has an output named
# ``logs``, so neither one overwrites the other.
COMPONENT_LOGS_KEY = "langflow.component.logs"


def native_tracing_enabled() -> bool:
    """Whether the native tracer records runs, read from ``LANGFLOW_NATIVE_TRACING``.

    Opt-out rather than opt-in so new deployments get tracing without extra config.
    """
    return os.getenv("LANGFLOW_NATIVE_TRACING", "true").lower() not in ("false", "0", "no")


def component_execution_number(span_id: str, component_id: str) -> int:
    """Return which build of ``component_id`` the span ``span_id`` records, counting from 1.

    ``reserve_component_span`` names the first build after the vertex and later builds
    ``<vertex_id>#2``, ``<vertex_id>#3``, and so on.
    """
    suffix = span_id.removeprefix(f"{component_id}#")
    if suffix != span_id and suffix.isdigit():
        return int(suffix)
    return 1


class NativeTracer(BaseTracer):
    """Tracer that stores execution traces in Langflow's database.

    This tracer captures:
    - Component-level traces (via add_trace/end_trace)
    - LangChain-level traces (via get_langchain_callback)

    Enabled by default. Disable with LANGFLOW_NATIVE_TRACING=false if needed.
    """

    def __init__(
        self,
        trace_name: str,
        trace_type: str,
        project_name: str,
        trace_id: UUID,
        flow_id: str | None = None,
        user_id: str | None = None,
        session_id: str | None = None,
    ) -> None:
        """Initialize the native tracer.

        Args:
            trace_name: Name of the trace (usually flow name + trace ID)
            trace_type: Type of trace (e.g., "chain")
            project_name: Project name for organization
            trace_id: Unique ID for this trace run
            flow_id: Flow ID (if not provided, extracted from trace_name)
            user_id: Optional user ID
            session_id: Session ID for grouping traces (defaults to trace_id if not provided)
        """
        self.trace_name = trace_name
        self.trace_type = trace_type
        self.project_name = project_name
        self.trace_id = trace_id
        self.user_id = user_id
        # Fallback to trace_id so session grouping always has a value in the DB.
        self.session_id = session_id or str(trace_id)
        # Prefer the explicit flow_id; fall back to parsing trace_name so callers
        # that don't pass flow_id separately still produce a usable value.
        self.flow_id = flow_id or (trace_name.split(" - ")[-1] if " - " in trace_name else trace_name)

        # OrderedDict preserves insertion order so spans flush in execution order.
        self.spans: dict[str, dict[str, Any]] = OrderedDict()
        self._component_build_counts: dict[str, int] = {}
        self._component_start_times: dict[str, datetime] = {}

        # Collected at end_trace time; written to DB in a single batch on flush.
        self.completed_spans: list[dict[str, Any]] = []

        # Keyed by LangChain run_id so on_*_end can look up the matching on_*_start data.
        self.langchain_spans: dict[UUID, dict[str, Any]] = {}

        # An agent inside another one has the callbacks of both. They share this, so that a run is one span: the
        # first callback that ends the run closes the span, and end_langchain_span ignores the second one.
        self._callback_runs: dict[UUID, dict[str, Any]] = {}

        # The tool calls of each tool span, and the tool calls whose results an agent had for its final answer. A call
        # is a component build and an id, because some models number their calls from zero in each response. If two
        # agents share a tool, both of their components report its span.
        self.tool_calls: dict[str, set[tuple[str | None, str | None]]] = {}
        self.answered_tool_calls: set[tuple[str | None, str | None]] = set()

        # Needed so get_langchain_callback() can set the correct parent span ID.
        self._current_component_id: str | None = None

        # Rolled up into the component span's attributes so the UI can show per-component token counts.
        self._component_tokens: dict[str, dict[str, int]] = {}

        self._start_time = datetime.now(tz=timezone.utc)

        # Awaited by TracingService.end_tracers() to guarantee the DB write completes before the response returns.
        self._flush_task: asyncio.Task | None = None

        self._ready = self._is_enabled()

    @staticmethod
    def _is_enabled() -> bool:
        """Opt-out rather than opt-in so new deployments get tracing without extra config."""
        return native_tracing_enabled()

    @property
    def ready(self) -> bool:
        """Expose _ready so callers can skip tracing setup when the tracer is disabled."""
        return self._ready

    def reserve_component_span(self, component_id: str) -> str:
        # Assign the ID before the component can create LangChain callbacks.
        build_number = self._component_build_counts.get(component_id, 0) + 1
        self._component_build_counts[component_id] = build_number
        # Keep the first-build ID so a resumed run updates its paused span.
        span_id = component_id if build_number == 1 else f"{component_id}#{build_number}"
        self._component_start_times[span_id] = datetime.now(tz=timezone.utc)
        return span_id

    @override
    def add_trace(
        self,
        trace_id: str,
        trace_name: str,
        trace_type: str,
        inputs: dict[str, Any],
        metadata: dict[str, Any] | None = None,
        vertex: Vertex | None = None,
    ) -> None:
        """Add a component-level trace span.

        Args:
            trace_id: Component ID
            trace_name: Component name + ID
            trace_type: Type of component
            inputs: Input data
            metadata: Optional metadata
            vertex: Optional vertex reference
        """
        if not self._ready:
            return

        start_time = self._component_start_times.pop(trace_id, None) or datetime.now(tz=timezone.utc)

        # Strip the original vertex ID, even when this build has a different span ID.
        component_id = vertex.id if vertex else trace_id
        name = trace_name.removesuffix(f" ({component_id})")
        # Only vertex builds are components; event spans (such as a resolved HITL gate) have no vertex.
        attributes: dict[str, Any] = {}
        if vertex is not None:
            attributes[COMPONENT_ID_ATTRIBUTE] = component_id
            attributes[COMPONENT_EXECUTION_ATTRIBUTE] = component_execution_number(trace_id, component_id)
        self.spans[trace_id] = {
            "id": trace_id,
            "name": name,
            "trace_type": trace_type,
            "inputs": serialize(inputs),
            "metadata": metadata or {},
            "start_time": start_time,
            "attributes": attributes,
        }

        # Stored so get_langchain_callback() can attach LangChain child spans to this component.
        self._current_component_id = trace_id

    @override
    def end_trace(
        self,
        trace_id: str,
        trace_name: str,
        outputs: dict[str, Any] | None = None,
        error: Exception | None = None,
        logs: Sequence[Log | dict] = (),
    ) -> None:
        """End a component-level trace span.

        Args:
            trace_id: Component ID
            trace_name: Component name
            outputs: Output data
            error: Optional error
            logs: Optional logs
        """
        if not self._ready:
            return

        end_time = datetime.now(tz=timezone.utc)

        span_info = self.spans.pop(trace_id, None)
        if not span_info:
            return

        start_time = span_info["start_time"]
        latency_ms = int((end_time - start_time).total_seconds() * 1000)

        attributes: dict[str, Any] = dict(span_info.get("attributes") or {})
        is_component = COMPONENT_ID_ATTRIBUTE in attributes
        output_names = [str(name) for name in outputs or {}]

        # Merge outputs, error, and logs into one dict so the DB stores a single JSON blob per span.
        # On a component span, an output named ``error`` or ``logs`` keeps its key: the error is
        # also in the span's ``error`` column, and the logs move to ``COMPONENT_LOGS_KEY``.
        output_data: dict[str, Any] = {}
        if outputs:
            output_data.update(outputs)
        # Some exceptions have no message, and a span without an error text counts as a success.
        error_text = (str(error) or type(error).__name__) if error else None
        if error_text and not (is_component and "error" in output_names):
            output_data["error"] = error_text
        if logs:
            logs_key = COMPONENT_LOGS_KEY if is_component and "logs" in output_names else "logs"
            output_data[logs_key] = [log if isinstance(log, dict) else log.model_dump() for log in logs]

        # Pop so tokens aren't double-counted if end_trace is called more than once for the same component.
        tokens = self._component_tokens.pop(trace_id, {})

        if is_component:
            attributes[COMPONENT_OUTPUT_NAMES_ATTRIBUTE] = output_names
        # Use OTel GenAI conventions so observability tools can parse token usage uniformly across providers
        if tokens.get("gen_ai.usage.input_tokens"):
            attributes["gen_ai.usage.input_tokens"] = tokens["gen_ai.usage.input_tokens"]
        if tokens.get("gen_ai.usage.output_tokens"):
            attributes["gen_ai.usage.output_tokens"] = tokens["gen_ai.usage.output_tokens"]

        self.completed_spans.append(
            self._build_completed_span(
                span_id=trace_id,
                name=span_info["name"],
                span_type=self._map_trace_type(span_info["trace_type"]),
                inputs=span_info["inputs"],
                outputs=serialize(output_data) if output_data else None,
                start_time=start_time,
                end_time=end_time,
                latency_ms=latency_ms,
                error=error_text,
                attributes=attributes,
                span_source="component",
            )
        )

        if self._current_component_id == trace_id:
            self._current_component_id = None

    @override
    def end(
        self,
        inputs: dict[str, Any],
        outputs: dict[str, Any],
        error: Exception | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """End the entire trace.

        Args:
            inputs: All accumulated inputs
            outputs: All accumulated outputs
            error: Optional error
            metadata: Optional metadata
        """
        if not self._ready:
            return

        # Store the task so TracingService.end_tracers() can await it before returning the response.
        try:
            loop = asyncio.get_running_loop()
            self._flush_task = loop.create_task(self._flush_to_database(error))
        except RuntimeError:
            # Called from a sync context (e.g. tests without an event loop) — data cannot be persisted.
            logger.error(
                "No running event loop for trace flush - trace data will be lost. Flow: %s, Spans: %d",
                self.flow_id,
                len(self.completed_spans),
            )

    async def wait_for_flush(self) -> None:
        """Wait for the flush task to complete.

        Called by TracingService after end() to ensure database write completes.
        """
        if self._flush_task is not None:
            try:
                await self._flush_task
            except Exception as e:  # noqa: BLE001
                logger.debug("Error waiting for flush: %s", e)

    def _finalize_pending_spans(self) -> None:
        """Force-complete spans that started but never received an end_trace.

        The terminal component's end event can be enqueued as ``end_tracers`` tears the trace
        worker down, so its end_trace may never run. Without this, that component (e.g. Chat
        Output) is silently missing from the persisted trace. Flush whatever started.
        """
        if not self.spans:
            return
        end_time = datetime.now(tz=timezone.utc)
        for trace_id, span_info in list(self.spans.items()):
            self.spans.pop(trace_id, None)
            start_time = span_info["start_time"]
            self.completed_spans.append(
                self._build_completed_span(
                    span_id=trace_id,
                    name=span_info["name"],
                    span_type=self._map_trace_type(span_info["trace_type"]),
                    inputs=span_info["inputs"],
                    outputs=None,
                    start_time=start_time,
                    end_time=end_time,
                    latency_ms=int((end_time - start_time).total_seconds() * 1000),
                    error=None,
                    # Identity only: no output names, because this component never reported a result.
                    attributes=dict(span_info.get("attributes") or {}),
                    span_source="component",
                )
            )

    async def _flush_to_database(self, error: Exception | None = None) -> None:
        """Persist the completed trace and all its spans in a single DB session to minimise round-trips."""
        self._finalize_pending_spans()
        try:
            from lfx.services.deps import session_scope

            from langflow.services.database.models.traces.model import SpanTable, TraceTable

            try:
                flow_uuid = UUID(self.flow_id)
            except (ValueError, TypeError):
                # Deterministic fallback so malformed flow_ids don't silently discard trace data.
                flow_uuid = uuid5(LANGFLOW_SPAN_NAMESPACE, f"invalid-flow-id:{self.flow_id}")
                logger.error(
                    "Invalid flow_id format — trace will be persisted with a sentinel flow_id. "
                    "flow_id=%r trace_id=%s sentinel_flow_id=%s",
                    self.flow_id,
                    self.trace_id,
                    flow_uuid,
                )

            end_time = datetime.now(tz=timezone.utc)
            total_latency_ms = int((end_time - self._start_time).total_seconds() * 1000)

            # Propagate any child span error to the trace so the UI can filter by status. A failed tool call doesn't
            # count if the agent got its result and still gave a final answer.
            has_span_errors = any(
                span.get("status") == SpanStatus.ERROR
                and self.answered_tool_calls.isdisjoint(self.tool_calls.get(span["id"], ()))
                for span in self.completed_spans
            )
            trace_status = SpanStatus.ERROR if (error or has_span_errors) else SpanStatus.OK

            # Only sum LangChain spans (component spans already aggregate their children's
            # tokens); OTel derives total from input+output as there is no standard total_tokens key.
            from langflow.services.tracing.formatting import safe_int_tokens

            total_tokens = sum(
                safe_int_tokens((span.get("attributes") or {}).get("gen_ai.usage.input_tokens"))
                + safe_int_tokens((span.get("attributes") or {}).get("gen_ai.usage.output_tokens"))
                for span in self.completed_spans
                if span.get("span_source") == "langchain"
            )

            async with session_scope() as session:
                trace = TraceTable(
                    id=self.trace_id,
                    name=self.trace_name,
                    flow_id=flow_uuid,
                    session_id=self.session_id,
                    status=trace_status,
                    start_time=self._start_time,
                    end_time=end_time,
                    total_latency_ms=total_latency_ms,
                    total_tokens=total_tokens,
                )
                await session.merge(trace)

                # Pre-compute UUIDs and topologically sort so parents are inserted before children
                # (required by PostgreSQL's immediate FK enforcement on span.parent_span_id → span.id).
                resolved = resolve_span_uuids(self.completed_spans, self.trace_id)
                resolved = topological_sort_spans(resolved)
                try:
                    resolved = leave_out_repeated_messages(resolved)
                except Exception:  # noqa: BLE001
                    logger.exception("Could not leave out repeated messages")

                for span_data, span_uuid, parent_uuid in resolved:
                    span = SpanTable(
                        id=span_uuid,
                        trace_id=self.trace_id,
                        parent_span_id=parent_uuid,
                        name=span_data["name"],
                        span_type=span_data["span_type"],
                        status=span_data["status"],
                        start_time=span_data["start_time"],
                        end_time=span_data["end_time"],
                        latency_ms=span_data["latency_ms"],
                        inputs=span_data["inputs"],
                        outputs=span_data["outputs"],
                        error=span_data.get("error"),
                        attributes=span_data.get("attributes") or {},
                    )
                    await session.merge(span)

                logger.debug("Flushed %d spans to database", len(self.completed_spans))

        except Exception:
            logger.exception("Error flushing trace data to database")
            raise

    @override
    def get_langchain_callback(self) -> BaseCallbackHandler | None:
        """Get a LangChain callback handler for deep tracing.

        Returns:
            NativeCallbackHandler instance or None if not ready.
        """
        if not self._ready:
            return None

        from langflow.services.tracing.native_callback import NativeCallbackHandler
        from langflow.services.tracing.service import component_context_var

        # The component task has its span ID even before the worker processes add_trace().
        component_context = component_context_var.get()
        component_span_id = self._current_component_id
        if component_context is not None:
            component_span_id = component_context.native_span_id or component_context.trace_id
        parent_span_id = resolve_span_uuid(component_span_id, self.trace_id) if component_span_id else None

        return NativeCallbackHandler(
            self, parent_span_id=parent_span_id, component_span_id=component_span_id, runs=self._callback_runs
        )

    def add_langchain_span(
        self,
        span_id: UUID,
        name: str,
        span_type: str,
        inputs: dict[str, Any],
        parent_span_id: UUID | None = None,
        model_name: str | None = None,
        provider: str | None = None,
    ) -> None:
        """Add a LangChain span (called from NativeCallbackHandler).

        Args:
            span_id: Unique span ID
            name: Span name
            span_type: Type of span (llm, tool, chain, retriever)
            inputs: Input data
            parent_span_id: Optional parent span ID
            model_name: Optional model name for LLM spans
            provider: Optional provider name for gen_ai.provider.name
        """
        if not self._ready:
            return

        start_time = datetime.now(tz=timezone.utc)

        # Keyed by span_id so end_langchain_span can look up the matching start data.
        self.langchain_spans[span_id] = {
            "id": str(span_id),
            "name": name,
            "span_type": span_type,
            "inputs": serialize(inputs),
            "start_time": start_time,
            "parent_span_id": parent_span_id,
            "model_name": model_name,
            "provider": provider,
        }

    def end_langchain_span(
        self,
        span_id: UUID,
        outputs: dict[str, Any] | None = None,
        error: str | None = None,
        latency_ms: int = 0,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        total_tokens: int | None = None,
        *,
        component_span_id: str | None = None,
    ) -> None:
        """End a LangChain span (called from NativeCallbackHandler).

        Args:
            span_id: Span ID to end
            outputs: Output data
            error: Error message if failed
            latency_ms: Execution time in milliseconds
            prompt_tokens: Number of prompt tokens
            completion_tokens: Number of completion tokens
            total_tokens: Total tokens used
            component_span_id: Component build that owns the callback
        """
        if not self._ready:
            return

        span_info = self.langchain_spans.pop(span_id, None)
        if not span_info:
            return

        end_time = datetime.now(tz=timezone.utc)
        start_time = span_info["start_time"]
        actual_latency = int((end_time - start_time).total_seconds() * 1000)

        # Roll up into the component span so the UI shows per-component token totals.
        component_span_id = component_span_id or self._current_component_id
        if total_tokens and component_span_id:
            tokens = self._component_tokens.setdefault(
                component_span_id,
                {
                    "gen_ai.usage.input_tokens": 0,
                    "gen_ai.usage.output_tokens": 0,
                },
            )
            tokens["gen_ai.usage.input_tokens"] += prompt_tokens or 0
            tokens["gen_ai.usage.output_tokens"] += completion_tokens or 0

        # Use OTel GenAI conventions so observability tools can parse LLM metrics uniformly
        lc_attributes: dict[str, Any] = {}
        if span_info.get("model_name"):
            # response.model captures the actual model used (vs request.model which may differ due to routing)
            lc_attributes["gen_ai.response.model"] = span_info["model_name"]
        if span_info.get("provider"):
            lc_attributes["gen_ai.provider.name"] = span_info["provider"]
        # Default to chat since most LLM usage in Langflow is conversational
        if span_info.get("span_type") == "llm":
            lc_attributes["gen_ai.operation.name"] = "chat"
        if prompt_tokens:
            lc_attributes["gen_ai.usage.input_tokens"] = prompt_tokens
        if completion_tokens:
            lc_attributes["gen_ai.usage.output_tokens"] = completion_tokens

        self.completed_spans.append(
            self._build_completed_span(
                span_id=span_info["id"],
                name=span_info["name"],
                span_type=self._map_trace_type(span_info["span_type"]),
                inputs=span_info["inputs"],
                outputs=serialize(outputs) if outputs else None,
                start_time=start_time,
                end_time=end_time,
                latency_ms=latency_ms or actual_latency,
                error=error,
                attributes=lc_attributes,
                span_source="langchain",
                parent_span_id=span_info.get("parent_span_id"),
            )
        )

    @staticmethod
    def _build_completed_span(
        *,
        span_id: str,
        name: str,
        span_type: SpanType,
        inputs: Any,
        outputs: Any = None,
        start_time: datetime,
        end_time: datetime,
        latency_ms: int,
        error: str | None = None,
        attributes: dict[str, Any] | None = None,
        span_source: str,
        parent_span_id: str | None = None,
    ) -> dict[str, Any]:
        """Build a completed span dict for storage.

        Args:
            span_id: Unique span identifier.
            name: Human-readable span name.
            span_type: Categorised span type enum value.
            inputs: Serialised input data.
            outputs: Serialised output data (or None).
            start_time: UTC datetime when the span started.
            end_time: UTC datetime when the span ended.
            latency_ms: Execution duration in milliseconds.
            error: Error message string, or None on success.
            attributes: OTel-style key/value attributes dict.
            span_source: Origin of the span ("component" or "langchain").
            parent_span_id: Optional parent span ID for nested spans.
        """
        span: dict[str, Any] = {
            "id": span_id,
            "name": name,
            "span_type": span_type,
            "inputs": inputs,
            "outputs": outputs,
            "start_time": start_time,
            "end_time": end_time,
            "latency_ms": latency_ms,
            "status": SpanStatus.ERROR if error else SpanStatus.OK,
            "error": error,
            "attributes": attributes or {},
            "span_source": span_source,
        }
        if parent_span_id is not None:
            span["parent_span_id"] = parent_span_id
        return span

    @staticmethod
    def _map_trace_type(trace_type: str) -> SpanType:
        """Normalise Langflow's string trace types to the SpanType enum, defaulting to CHAIN for unknown values."""
        return TYPE_MAP.get(trace_type.lower(), SpanType.CHAIN)
