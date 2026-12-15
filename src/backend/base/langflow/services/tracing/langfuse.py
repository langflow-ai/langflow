from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import os
import threading
from collections import OrderedDict
from dataclasses import dataclass
from functools import cache
from typing import TYPE_CHECKING, Any
from uuid import UUID

from lfx.log.logger import logger
from typing_extensions import override

from langflow.serialization.serialization import serialize
from langflow.services.tracing.base import BaseTracer

if TYPE_CHECKING:
    from collections.abc import Sequence

    from langchain_core.callbacks.base import BaseCallbackHandler
    from langfuse import Langfuse
    from langfuse._client.span import LangfuseSpan
    from langfuse.types import TraceContext
    from lfx.graph.vertex.base import Vertex

    from langflow.services.tracing.schema import Log


LANGFUSE_FEEDBACK_SCORE_NAME = "user-feedback"
LANGFUSE_MAX_ATTRIBUTE_LENGTH = 200
_LANGFUSE_PROPAGATION_CONTEXT_KEYS = {
    "user_id": "langfuse.propagated.user_id",
    "session_id": "langfuse.propagated.session_id",
    "metadata": "langfuse.propagated.metadata",
    "trace_name": "langfuse.propagated.trace_name",
}


def _normalize_vendor_session_id(session_id: str | None) -> str | None:
    """Keep Langflow session IDs intact while making oversized vendor values valid."""
    if session_id is None or (session_id.isascii() and len(session_id) <= LANGFUSE_MAX_ATTRIBUTE_LENGTH):
        return session_id
    digest = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
    return f"langflow-session-{digest}"


def _context_without_langfuse_attributes(context: Any) -> Any:
    """Copy an OTel context without inherited Langfuse propagation values."""
    from opentelemetry import baggage

    clean_context = context.copy()
    for key in list(clean_context):
        if isinstance(key, str) and key.startswith("langfuse.propagated."):
            del clean_context[key]
    inherited_baggage = baggage.get_all(context=clean_context)
    clean_context = baggage.clear(context=clean_context)
    for key, value in inherited_baggage.items():
        if not key.startswith("langfuse_"):
            clean_context = baggage.set_baggage(key, value, context=clean_context)
    return clean_context


@dataclass
class _CallbackPropagationScope:
    """One callback observation's active propagation context."""

    observation: Any
    invocation_marker: object | None = None
    invocation_runs: set[UUID] | None = None
    context_token: Any = None
    guard_token: Any = None
    completed: bool = False
    pending_activation: bool = False


@dataclass
class _CallbackPropagationState:
    """Callback scopes owned by one execution context."""

    owner: Any
    caller_context: Any
    scopes: dict[UUID, _CallbackPropagationScope]
    active_run_id: UUID | None = None


def _normalize_boundary_messages(value: Any) -> Any:
    """Replace Langflow messages with their text while preserving container shape."""
    from lfx.schema.message import Message

    if isinstance(value, Message):
        return value.get_text()
    if isinstance(value, dict):
        return {key: _normalize_boundary_messages(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_normalize_boundary_messages(item) for item in value]
    return value


def _serialize_component_boundary(component_output: Any) -> Any:
    """Collapse a sole component output and normalize Langflow messages to text."""
    value = (
        next(iter(component_output.values()))
        if isinstance(component_output, dict) and len(component_output) == 1
        else component_output
    )
    return serialize(_normalize_boundary_messages(value))


def _trace_boundary_value(
    component_values: dict[str, Any],
    boundary_traces: dict[str, str],
    *,
    fallback_component_values: dict[str, Any] | None = None,
    prefer_fallback_trace_ids: set[str] | None = None,
) -> tuple[bool, Any]:
    """Return marked graph-boundary outputs in deterministic component-id order."""
    values = []
    prefer_fallback_trace_ids = prefer_fallback_trace_ids or set()
    for trace_id, trace_name in sorted(boundary_traces.items()):
        sources = (
            (fallback_component_values, component_values)
            if trace_id in prefer_fallback_trace_ids
            else (component_values, fallback_component_values)
        )
        for source in sources:
            if source is None or trace_name not in source:
                continue
            component_value = source[trace_name]
            if isinstance(component_value, dict) and not component_value:
                continue
            values.append(_serialize_component_boundary(component_value))
            break

    if not values:
        return False, None
    return True, values[0] if len(boundary_traces) == 1 else values


class _SharedClient:
    """Process-wide cached Langfuse client.

    The Langfuse SDK spawns background threads per client instantiation
    (task_manager, prompt_cache, OTel exporters) and never joins them, so
    creating one per flow run leaks threads under load.
    See https://github.com/langflow-ai/langflow/issues/9066.
    """

    lock: threading.Lock = threading.Lock()
    client: Langfuse | None = None
    key: tuple[str, str, str] | None = None


def _get_or_create_shared_client(config: dict) -> Langfuse:
    """Return a process-wide Langfuse client, creating it once per credential set.

    Keyed by (secret_key, public_key, host) so credential rotation produces a
    fresh client rather than reusing a stale one.

    An isolated OpenTelemetry ``TracerProvider`` is passed to ``Langfuse(...)``
    so the SDK does not register itself as the global tracer provider. Without
    this, any library that uses the global provider (notably
    ``FastAPIInstrumentor`` in ``langflow.main``) would emit every HTTP request
    as a span into Langfuse, polluting traces with unrelated routes like health
    checks and flow list calls. See
    https://github.com/langflow-ai/langflow/issues/13319.
    """
    from langfuse import Langfuse
    from opentelemetry.sdk.trace import TracerProvider

    key = (config["secret_key"], config["public_key"], config["host"])
    with _SharedClient.lock:
        if _SharedClient.client is None or _SharedClient.key != key:
            isolated_tracer_provider = TracerProvider()
            _SharedClient.client = Langfuse(**config, tracer_provider=isolated_tracer_provider)
            _SharedClient.key = key
        return _SharedClient.client


def _reset_shared_client_for_tests() -> None:
    """Test-only hook: stop background workers before clearing the cached client.

    Also clears the langfuse SDK's own process-global resource-manager registry
    (keyed by public_key); without it a prior test's client leaks into the next —
    e.g. a real-SDK test resolves to a stale manager with no in-memory exporter.
    """
    with _SharedClient.lock:
        _SharedClient.client = None
        _SharedClient.key = None
    with contextlib.suppress(Exception):
        from langfuse._client.resource_manager import LangfuseResourceManager
        from langfuse._client.span_processor import LangfuseSpanProcessor

        for resources in tuple(LangfuseResourceManager._instances.values()):
            resources.shutdown()
            resources.prompt_cache._task_manager.shutdown()
            if resources.tracer_provider is not None:
                # The SDK can adopt an application provider, so detach only its own processors.
                multiprocessor = resources.tracer_provider._active_span_processor
                with multiprocessor._lock:
                    processors = multiprocessor._span_processors
                    owned = tuple(processor for processor in processors if isinstance(processor, LangfuseSpanProcessor))
                    multiprocessor._span_processors = tuple(
                        processor for processor in processors if processor not in owned
                    )
                for processor in owned:
                    processor.shutdown()
        LangfuseResourceManager._instances.clear()


def normalize_langfuse_trace_id(trace_id: UUID | str | None) -> str | None:
    """Normalize a Langfuse trace identifier to 32-char hex format."""
    if trace_id is None:
        return None
    if isinstance(trace_id, UUID):
        return trace_id.hex
    normalized = str(trace_id).replace("-", "").strip()
    return normalized or None


def feedback_score_id(message_id: UUID | str) -> str:
    """Build a stable Langfuse score id from a message id."""
    if isinstance(message_id, UUID):
        return message_id.hex
    return str(message_id).replace("-", "")


def langfuse_is_configured() -> bool:
    """Whether Langfuse credentials are set in the environment."""
    return bool(LangFuseTracer._get_config())


def _get_langfuse_client():
    """Return the shared, process-wide Langfuse client.

    Callers must gate on `langfuse_is_configured()` being truthy; this raises
    rather than silently no-opping so background-task failures don't
    disappear into the void.
    """
    config = LangFuseTracer._get_config()
    if not config:
        msg = (
            "Langfuse credentials missing — set LANGFUSE_SECRET_KEY, LANGFUSE_PUBLIC_KEY, "
            "and LANGFUSE_HOST (or LANGFUSE_BASE_URL)."
        )
        raise RuntimeError(msg)
    return _get_or_create_shared_client(config)


def sync_feedback_score(
    *,
    message_id: UUID | str,
    trace_id: UUID | str | None,
    session_id: str,
    flow_id: UUID | str | None,
    sender: str,
    positive_feedback: bool,
) -> None:
    """Send message feedback to Langfuse as a trace-linked score.

    Callers must gate this on tracing being enabled and Langfuse being
    configured; this function raises rather than silently no-opping so
    background-task failures surface in logs.
    """
    normalized_trace_id = normalize_langfuse_trace_id(trace_id)
    if not normalized_trace_id:
        msg = f"Cannot sync feedback score without a Langfuse trace id (message_id={message_id})."
        raise ValueError(msg)

    client = _get_langfuse_client()
    client.create_score(
        name=LANGFUSE_FEEDBACK_SCORE_NAME,
        value=1.0 if positive_feedback else 0.0,
        trace_id=normalized_trace_id,
        score_id=feedback_score_id(message_id),
        data_type="BOOLEAN",
        comment="positive" if positive_feedback else "negative",
        metadata={
            "message_id": str(message_id),
            "session_id": session_id,
            "flow_id": str(flow_id) if flow_id else None,
            "sender": sender,
        },
    )
    client.flush()


def delete_feedback_score(*, message_id: UUID | str) -> None:
    """Delete the Langfuse feedback score previously synced for a message.

    Used when a user clears their thumbs up/down so Langfuse stays in sync
    with Langflow's UI state. Callers must gate on tracing being enabled
    and Langfuse being configured. Langfuse v4 moved the legacy score-delete
    endpoint under ``client.api.legacy.score_v1``.
    """
    client = _get_langfuse_client()
    legacy_api = getattr(getattr(client.api, "legacy", None), "score_v1", None)
    score_api = legacy_api or getattr(client.api, "score", None)
    delete_score = getattr(score_api, "delete", None)
    if delete_score is None:
        logger.warning(
            "Langfuse does not support deleting feedback scores in this SDK; leaving score {} unchanged",
            feedback_score_id(message_id),
        )
        return
    delete_score(score_id=feedback_score_id(message_id))


@cache
def _langchain_handler_cls(base_cls: type) -> type:
    """Add flow attributes to the observations activated by the Langfuse v4 handler."""

    class _FlowCallbackHandler(base_cls):  # type: ignore[misc, valid-type]
        def __init__(self, *, trace_attributes: dict[str, Any], **kwargs: Any) -> None:
            super().__init__(**kwargs)
            # Langflow owns a lexical invocation scope around model calls. Keep
            # callbacks inline so the model task inherits active attribution;
            # the lexical scope, not callback completion, restores the caller.
            self.run_inline = True
            self._trace_attributes = trace_attributes
            self._attribute_state: contextvars.ContextVar[_CallbackPropagationState | None] = contextvars.ContextVar(
                "langflow_langfuse_callback_state", default=None
            )
            self._context_guard: contextvars.ContextVar[object | None] = contextvars.ContextVar(
                "langflow_langfuse_context_guard", default=None
            )
            self._invocation_marker: contextvars.ContextVar[object | None] = contextvars.ContextVar(
                "langflow_langfuse_invocation_marker", default=None
            )
            self._states_by_run: dict[UUID, _CallbackPropagationState] = {}
            self._invocation_runs: contextvars.ContextVar[set[UUID] | None] = contextvars.ContextVar(
                "langflow_langfuse_invocation_runs", default=None
            )

        def __deepcopy__(self, memo: dict[int, Any]) -> Any:
            # Component snapshots must reuse the callback and its SDK client (#13965).
            memo[id(self)] = self
            return self

        def __copy__(self) -> Any:
            return self

        @contextlib.contextmanager
        def langflow_invocation_scope(self):
            """Keep this handler's Langfuse attributes active for one invocation."""
            from langfuse import propagate_attributes
            from opentelemetry import context, trace

            clean_context = _context_without_langfuse_attributes(context.get_current())
            clean_context = trace.set_span_in_context(trace.INVALID_SPAN, clean_context)
            token = context.attach(clean_context)
            invocation_marker = object()
            marker_token = self._invocation_marker.set(invocation_marker)
            runs: set[UUID] = set()
            runs_token = self._invocation_runs.set(runs)
            try:
                with propagate_attributes(**self._trace_attributes):
                    yield
            except asyncio.CancelledError:
                for run_id in tuple(runs):
                    # LangGraph may exit before dispatching an end callback for a child.
                    with contextlib.suppress(Exception):
                        observation = self._detach_observation(run_id)
                        if observation is not None:
                            observation.update(level="WARNING", status_message="Canceled").end()
                raise
            finally:
                self._cleanup_invocation_scopes(invocation_marker)
                self._invocation_marker.reset(marker_token)
                self._invocation_runs.reset(runs_token)
                context.detach(token)

        def _get_error_level_and_status_message(self, error: BaseException) -> tuple[str, str]:
            if isinstance(error, asyncio.CancelledError):
                return "WARNING", "Canceled"
            return super()._get_error_level_and_status_message(error)

        @staticmethod
        def _execution_owner() -> Any:
            try:
                return asyncio.current_task()
            except RuntimeError:
                return threading.get_ident()

        def _state(self) -> _CallbackPropagationState:
            state = self._attribute_state.get()
            owner = self._execution_owner()
            if state is None or state.owner != owner:
                from opentelemetry import context

                state = _CallbackPropagationState(owner, context.get_current(), {})
                self._attribute_state.set(state)
            return state

        def _deactivate_attribute_scope(self, state: _CallbackPropagationState | None = None) -> bool:
            state = state or self._state()
            if state.active_run_id is None:
                return True
            scope = state.scopes.get(state.active_run_id)
            if scope is None:
                # LangChain may deliver callbacks from copied execution contexts;
                # a sibling can have already removed this run from the shared
                # state before its completion callback arrives.
                state.active_run_id = None
                return True
            if scope.context_token is not None:
                # AsyncCallbackManager may run start/end in different copied
                # contextvars contexts. Detach only in the owning context; the
                # lexical invocation scope owns caller-task restoration.
                try:
                    self._context_guard.reset(scope.guard_token)
                except (RuntimeError, ValueError):
                    # A copied ContextVar context cannot reset the guard token
                    # created by its owner. Leave the token and scope intact so
                    # the owner can detach them when its callback arrives.
                    return False
                from opentelemetry import context

                context.detach(scope.context_token)
                scope.context_token = None
                scope.guard_token = None
            state.active_run_id = None
            return True

        def _remove_scope(self, state: _CallbackPropagationState, run_id: UUID) -> None:
            if self._states_by_run.get(run_id) is state:
                self._states_by_run.pop(run_id, None)
            scope = state.scopes.pop(run_id, None)
            if scope is not None and scope.invocation_runs is not None:
                scope.invocation_runs.discard(run_id)

        def _reactivate_latest_scope(self, state: _CallbackPropagationState, invocation_marker: object | None) -> None:
            """Restore the latest live scope without resurrecting a completed sibling."""
            state.active_run_id = None
            for run_id, scope in reversed(tuple(state.scopes.items())):
                if scope.completed or scope.pending_activation or scope.invocation_marker is not invocation_marker:
                    continue
                self._activate_attribute_scope(run_id)
                return

        def _cleanup_invocation_scopes(self, invocation_marker: object) -> None:
            """Release callback scopes left by completions in copied contexts."""
            owner = self._execution_owner()
            for run_id, state in tuple(self._states_by_run.items()):
                scope = state.scopes.get(run_id)
                if scope is None or scope.invocation_marker is not invocation_marker or state.owner != owner:
                    continue

                was_active = state.active_run_id == run_id
                if was_active and not self._deactivate_attribute_scope(state):
                    continue

                self._remove_scope(state, run_id)
                if not state.scopes:
                    self._attribute_state.set(None)

        def _activate_attribute_scope(self, run_id: UUID) -> None:
            from opentelemetry import context, trace

            state = self._state()
            scope = state.scopes[run_id]
            base_context = _context_without_langfuse_attributes(state.caller_context)
            observation_span = getattr(scope.observation, "_otel_span", None)
            if observation_span is not None:
                base_context = trace.set_span_in_context(observation_span, base_context)
            for key in ("user_id", "session_id", "trace_name"):
                value = self._trace_attributes.get(key)
                if value is not None:
                    base_context = context.set_value(
                        _LANGFUSE_PROPAGATION_CONTEXT_KEYS[key], value, context=base_context
                    )
            metadata = self._trace_attributes.get("metadata")
            if metadata:
                base_context = context.set_value(
                    _LANGFUSE_PROPAGATION_CONTEXT_KEYS["metadata"], metadata, context=base_context
                )
            if observation_span is not None and observation_span.is_recording():
                if (user_id := self._trace_attributes.get("user_id")) is not None:
                    observation_span.set_attribute("user.id", user_id)
                if (session_id := self._trace_attributes.get("session_id")) is not None:
                    observation_span.set_attribute("session.id", session_id)
                if (trace_name := self._trace_attributes.get("trace_name")) is not None:
                    observation_span.set_attribute("langfuse.trace.name", trace_name)
                for key, value in (metadata or {}).items():
                    observation_span.set_attribute(f"langfuse.observation.metadata.{key}", str(value))
            scope.guard_token = self._context_guard.set(object())
            scope.context_token = context.attach(base_context)
            state.active_run_id = run_id

        def _attach_observation(self, run_id: UUID, observation: Any) -> None:
            state = self._state()
            # Keep one SDK propagation token active at a time. LangChain can
            # complete sibling runs out of order, for which nested SDK tokens
            # cannot be detached safely.
            previous_run_id = state.active_run_id
            deactivated = self._deactivate_attribute_scope(state)
            if deactivated and previous_run_id is not None:
                previous_scope = state.scopes.get(previous_run_id)
                if previous_scope is not None and previous_scope.completed:
                    self._remove_scope(state, previous_run_id)
            super()._attach_observation(run_id, observation)
            scope = _CallbackPropagationScope(
                observation=observation,
                invocation_marker=self._invocation_marker.get(),
                invocation_runs=self._invocation_runs.get(),
                pending_activation=not deactivated,
            )
            if scope.invocation_runs is not None:
                scope.invocation_runs.add(run_id)
            state.scopes[run_id] = scope
            self._states_by_run[run_id] = state
            if deactivated:
                self._activate_attribute_scope(run_id)

        def _detach_observation(self, run_id: UUID) -> Any:
            # Deactivate before the base handler detaches its observation token;
            # this keeps the SDK token and attribute scope paired.
            state = self._states_by_run.get(run_id) or self._state()
            owner = self._execution_owner()
            if state.owner != owner:
                # A completion callback in a copied task may finish the SDK
                # observation, but only its owner can detach the OTel token.
                scope = state.scopes.get(run_id)
                if scope is not None:
                    scope.completed = True
                result = super()._detach_observation(run_id)
                if scope is None:
                    return result
                owner_task = state.owner if isinstance(state.owner, asyncio.Task) else None
                if scope.context_token is None or (owner_task is not None and owner_task.done()):
                    self._remove_scope(state, run_id)
                elif owner_task is not None:
                    # A child task may exit outside the lexical invocation that created this scope.
                    def discard_when_done(_task: asyncio.Task) -> None:
                        self._remove_scope(state, run_id)

                    owner_task.get_loop().call_soon_threadsafe(
                        owner_task.add_done_callback, discard_when_done, context=contextvars.Context()
                    )
                return result
            deactivated = True
            was_active = state.active_run_id == run_id
            if state.active_run_id == run_id:
                deactivated = self._deactivate_attribute_scope(state)
            result = super()._detach_observation(run_id)
            if not deactivated and state.active_run_id == run_id:
                # The completion callback finished the SDK observation, but
                # the OTel token remains owned by the context that attached it.
                if scope := state.scopes.get(run_id):
                    scope.completed = True
                return result
            scope = state.scopes.get(run_id)
            invocation_marker = scope.invocation_marker if scope is not None else None
            self._remove_scope(state, run_id)
            if was_active and state.owner == self._execution_owner():
                self._reactivate_latest_scope(state, invocation_marker)
            elif not state.scopes and state.owner == self._execution_owner():
                self._attribute_state.set(None)
            return result

    return _FlowCallbackHandler


class LangFuseTracer(BaseTracer):
    """LangFuse tracer implementation using the Langfuse v4 API.

    The v4 API uses OpenTelemetry-based observations instead of the v2 trace/span pattern.
    See: https://langfuse.com/docs/observability/sdk/upgrade-path
    """

    flow_id: str
    flow_name: str
    flow_display_name: str
    _trace_context: TraceContext
    langfuse_trace_id: str | None
    _trace_metadata: dict[str, str]

    def __init__(
        self,
        trace_name: str,
        trace_type: str,
        project_name: str,
        trace_id: UUID,
        user_id: str | None = None,
        session_id: str | None = None,
        tracing_user_id: str | None = None,
    ) -> None:
        self.project_name = project_name
        self.trace_name = trace_name
        self.trace_type = trace_type
        self.trace_id = trace_id
        # ``user_id`` stays the authenticated user (drives ``trace.userId``); ``tracing_user_id`` is
        # stamped into metadata as ``langflow.tracing_user_id`` instead of overriding it (#9505).
        self.user_id = user_id
        self.tracing_user_id = tracing_user_id
        self.session_id = session_id
        # ``trace_name`` arrives as ``f"{flow_name} - {flow_id}"`` (lfx graph/base.py). Split from the
        # right so a display name that itself contains " - " survives intact.
        self.flow_name, _, self.flow_id = trace_name.rpartition(" - ")
        # The graph formats a missing flow name as the literal "None". Detect it like the LangWatch and
        # Arize tracers do, but fall back to the flow id (not the project name) so the trace stays
        # uniquely identifiable.
        self.flow_display_name = self.flow_name if self.flow_name and self.flow_name != "None" else self.flow_id
        self.spans: dict[str, LangfuseSpan] = OrderedDict()
        self._input_trace_names: dict[str, str] = {}
        self._output_trace_names: dict[str, str] = {}
        self.langfuse_trace_id = None
        self._trace_metadata = {}

        config = self._get_config()
        self._ready: bool = self._setup_langfuse(config) if config else False

    @property
    def ready(self):
        return self._ready

    def _setup_langfuse(self, config: dict) -> bool:
        """Initialize langfuse client and create root span for the flow.

        Uses the Langfuse v4 observation API with trace_context
        instead of using the removed trace() method.

        Setup failures are logged at WARNING level so users see why traces
        are missing rather than silently getting a no-op tracer. The Langfuse
        v3 SDK uses ``pydantic.v1.BaseModel`` internally, which only supports
        Python 3.14 starting with ``pydantic>=2.13``; on older pydantic
        versions, importing langfuse raises ``pydantic.v1.errors.ConfigError``
        on Python 3.14, which the broad exception handler below previously
        swallowed at debug level. See
        https://github.com/langflow-ai/langflow/issues/13317.
        """
        try:
            from langfuse import Langfuse
            from langfuse.types import TraceContext

            self._client = _get_or_create_shared_client(config)

            # Health check using public API
            try:
                if not self._client.auth_check():
                    logger.warning("Langfuse authentication failed; check LANGFUSE_SECRET_KEY and LANGFUSE_PUBLIC_KEY.")
                    return False
            except Exception as e:  # noqa: BLE001
                logger.warning(f"Cannot connect to Langfuse at {config.get('host')!r}: {e}")
                return False

            # Create a deterministic trace ID from the UUID (Langfuse requires 32-char hex)
            langfuse_trace_id = Langfuse.create_trace_id(seed=str(self.trace_id))
            self.langfuse_trace_id = langfuse_trace_id
            # parent_span_id is NotRequired but ty doesn't fully support this yet
            self._trace_context = TraceContext(trace_id=langfuse_trace_id)  # type: ignore[call-arg]

            # Langfuse v4 propagates trace-level attributes while observations
            # are created. Keep the metadata string-valued as required by the
            # SDK so every child observation receives the same attributes.
            self._trace_metadata = {"flow_id": self.flow_id, "project_name": self.project_name}
            if self.tracing_user_id and self.tracing_user_id != self.user_id:
                self._trace_metadata["langflow.tracing_user_id"] = self.tracing_user_id

            # Create the root observation for the flow. This also creates the
            # trace implicitly, and replaces the removed ``update_trace`` calls.
            # It is named after the flow so traces can be found by name in
            # Langfuse; the id stays in metadata.
            from opentelemetry import trace

            with (
                self._observation_attributes(),
                self._client.start_as_current_observation(
                    name=self.flow_display_name,
                    as_type="span",
                    trace_context=self._trace_context,
                    metadata=self._trace_metadata,
                    end_on_exit=False,
                ) as root_span,
            ):
                self._root_span = root_span
                self._root_otel_span = trace.get_current_span()

        except ImportError:
            logger.exception("Could not import langfuse. Please install it with `pip install langfuse`.")
            return False

        except Exception:  # noqa: BLE001
            # logger.exception emits at ERROR level with full traceback so users
            # see the real cause (e.g. pydantic.v1 incompatibility on Python
            # 3.14 with pydantic<2.13) instead of silently getting no traces.
            logger.exception("Error setting up LangFuse tracer")
            return False

        return True

    @override
    def add_trace(
        self,
        trace_id: str,  # actually component id
        trace_name: str,
        trace_type: str,
        inputs: dict[str, Any],
        metadata: dict[str, Any] | None = None,
        vertex: Vertex | None = None,
    ) -> None:
        if not self._ready:
            return

        metadata_: dict = {"from_langflow_component": True, "component_id": trace_id}
        metadata_ |= {"trace_type": trace_type} if trace_type else {}
        metadata_ |= metadata or {}

        name = trace_name.removesuffix(f" ({trace_id})")

        if vertex is not None:
            if vertex.is_input:
                self._input_trace_names[trace_id] = trace_name
            if vertex.is_output:
                self._output_trace_names[trace_id] = trace_name

        # Create a child observation under the root observation. Re-enter the
        # propagation context for each observation because flow callbacks may
        # run in different async contexts.
        with self._observation_attributes():
            span = self._root_span.start_observation(
                name=name,
                as_type="span",
                input=serialize(inputs),
                metadata=serialize(metadata_),
            )

        self.spans[trace_id] = span

    @override
    def end_trace(
        self,
        trace_id: str,
        trace_name: str,
        outputs: dict[str, Any] | None = None,
        error: Exception | None = None,
        logs: Sequence[Log | dict] = (),
    ) -> None:
        if not self._ready:
            return

        span = self.spans.pop(trace_id, None)
        if span:
            output: dict = {}
            output |= outputs or {}
            output |= {"error": str(error)} if error else {}
            output |= {"logs": list(logs)} if logs else {}

            # Update span with output and end it
            span.update(output=serialize(output))
            span.end()

    @override
    def end(
        self,
        inputs: dict[str, Any],
        outputs: dict[str, Any],
        error: Exception | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        if not self._ready:
            return

        # Keep the evaluator-facing graph-boundary contract that the v3
        # integration exposed through ``update_trace``. In v4 the root
        # observation is the trace-level record, so write the selected
        # boundary values directly to it instead of dropping that distinction.
        inputs_ser = serialize(inputs)
        outputs_ser = serialize(outputs)
        metadata_ser = serialize(metadata) if metadata else None

        dual_role_trace_ids = self._input_trace_names.keys() & self._output_trace_names.keys()
        input_found, trace_input = _trace_boundary_value(
            outputs,
            self._input_trace_names,
            fallback_component_values=inputs,
            prefer_fallback_trace_ids=dual_role_trace_ids,
        )
        if not input_found:
            trace_input = inputs_ser

        output_found, trace_output = _trace_boundary_value(outputs, self._output_trace_names)
        if not output_found:
            trace_output = outputs_ser

        # Langfuse v4 no longer exposes a separate ``update_trace`` API; the
        # root observation is the trace-level record.
        self._root_span.update(
            input={"input": trace_input},
            output={"output": trace_output},
            metadata=metadata_ser,
        )
        self._update_trace_metadata(metadata_ser)
        self._root_span.set_trace_io(input={"input": trace_input}, output={"output": trace_output})

        if metadata and metadata.get("status") == "cancelled":
            for span in self.spans.values():
                span.update(level="WARNING", status_message="Canceled").end()
            self.spans.clear()
            self._root_span.update(level="WARNING", status_message="Canceled")

        # End the root span
        self._root_span.end()

        # Flush buffered events so they are delivered before the flow finishes.
        # Best-effort: if the upstream is unreachable we still want flow end to
        # complete without raising.
        try:
            self._client.flush()
        except Exception as e:  # noqa: BLE001
            logger.debug(f"Error flushing Langfuse client: {e}")

    def _update_trace_metadata(self, metadata: dict[str, Any] | None) -> None:
        """Apply final metadata to the existing root trace through the SDK API.

        ``LangfuseSpan.update(metadata=...)`` writes observation metadata. The
        v4 SDK's public ``propagate_attributes`` API writes trace metadata, but
        only on its current OTel span. Temporarily making the existing root
        current preserves the trace-level contract without changing the caller's
        context or the root's boundary input/output attributes.
        """
        if not metadata:
            return

        from langfuse import propagate_attributes
        from opentelemetry import trace

        root_otel_span = getattr(self, "_root_otel_span", None)
        if root_otel_span is None or not root_otel_span.is_recording():
            return

        with trace.use_span(root_otel_span), propagate_attributes(metadata=metadata):
            pass

    def _attributes(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "session_id": _normalize_vendor_session_id(self.session_id),
            "metadata": self._trace_metadata,
            "trace_name": self.flow_display_name,
        }

    @contextlib.contextmanager
    def _observation_attributes(self):
        from langfuse import propagate_attributes
        from opentelemetry import context, trace

        # Start from a copy without inherited Langfuse attributes. The SDK
        # merges metadata and ignores None values, so entering directly from an
        # ambient flow can otherwise leak its user/session into this flow.
        clean_context = _context_without_langfuse_attributes(context.get_current())
        clean_context = trace.set_span_in_context(trace.INVALID_SPAN, clean_context)
        context_token = context.attach(clean_context)
        try:
            # Explicit trace_context parents on the observation keep the flow
            # linked while the invalid active span prevents caller-span mutation.
            with propagate_attributes(**self._attributes()):
                yield
        finally:
            context.detach(context_token)

    @contextlib.contextmanager
    def langflow_invocation_scope(self):
        """Keep Langfuse attributes active for one caller-owned model invocation."""
        from langfuse import propagate_attributes
        from opentelemetry import context, trace

        clean_context = _context_without_langfuse_attributes(context.get_current())
        clean_context = trace.set_span_in_context(trace.INVALID_SPAN, clean_context)
        token = context.attach(clean_context)
        try:
            with propagate_attributes(**self._attributes()):
                yield
        finally:
            context.detach(token)

    def get_langchain_callback(self) -> BaseCallbackHandler | None:
        if not self._ready:
            return None

        try:
            from langfuse.langchain import CallbackHandler

            # Nest LangChain work under the most recent open component span when
            # there is one, else under the flow root span. Both share the flow
            # trace_id, so generations stay attributed to the flow's user/session.
            parent_span = next(reversed(self.spans.values())) if self.spans else self._root_span
            trace_ctx: TraceContext = {
                "trace_id": self._trace_context["trace_id"],
                "parent_span_id": parent_span.id,
            }

            # Langfuse v4 honors the explicit parent for bare LLMs and wrapped chains.
            handler = _langchain_handler_cls(CallbackHandler)(
                trace_context=trace_ctx, trace_attributes=self._attributes()
            )

        except (ImportError, ValueError, TypeError) as e:
            logger.debug(f"Error creating LangChain callback handler: {e}")
            return None
        else:
            return handler

    @staticmethod
    def _get_config() -> dict:
        secret_key = os.getenv("LANGFUSE_SECRET_KEY", None)
        public_key = os.getenv("LANGFUSE_PUBLIC_KEY", None)
        host = os.getenv("LANGFUSE_BASE_URL") or os.getenv("LANGFUSE_HOST")
        if secret_key and public_key and host:
            return {"secret_key": secret_key, "public_key": public_key, "host": host}
        return {}
