"""Ambient flow and owner scope for chat-memory retrieval.

Langflow executes the *frozen* component ``code`` embedded in each saved flow, not the installed
library version (see ``lfx.interface.initialize.loading.instantiate_class`` ->
``eval_custom_component_code``). A flow saved before PR #13087 therefore carries the old
``MemoryComponent.retrieve_messages`` that calls ``aget_messages`` WITHOUT ``flow_id`` and leaks
chat history across flows on a colliding ``session_id`` (issue #13059) — even on a patched server,
because the fix only updated the library default, not code already frozen into saved flows.

ContextVars carry the executing graph's ``flow_id`` and resolved message owner for the
duration of a component's execution (``get_instance_results``). Backend chat-memory
operations use both predicates even when frozen code omits them. Unscoped callers fail
closed; trusted service callers outside a graph may supply both IDs explicitly.
"""

from __future__ import annotations

import contextvars
from typing import TYPE_CHECKING, Any, Literal
from uuid import NAMESPACE_DNS, UUID, uuid5

if TYPE_CHECKING:
    from lfx.services.authorization.base import ExecutionPrincipal

# Fixed namespace for turning an opaque (non-UUID) serving-plane end-user id into a
# stable UUID for the UUID-typed ``message.user_id`` column. ``uuid5`` is a pure
# function of (namespace, name), so the same end-user string always maps to the same
# UUID — across processes and pods — which is what makes the derived owner id usable
# as a durable, cross-pod query key. Any consumer that queries ``message.user_id`` by
# a raw end-user id (e.g. the Monitor API filter) MUST derive it through
# :func:`derive_message_owner_uuid` so the query matches what the write stamped.
_END_USER_UUID_NAMESPACE = uuid5(NAMESPACE_DNS, "end-user.serving.langflow.ai")

_current_flow_id: contextvars.ContextVar[str | UUID | None] = contextvars.ContextVar(
    "lfx_current_flow_id",
)


def get_current_flow_id() -> str | UUID | None:
    """Return the ``flow_id`` of the graph currently executing, or ``None`` outside a graph run."""
    return _current_flow_id.get(None)


def has_current_flow_scope() -> bool:
    """Distinguish a graph with no flow ID from code outside a graph run."""
    try:
        _current_flow_id.get()
    except LookupError:
        return False
    return True


def set_current_flow_id(flow_id: str | UUID | None) -> contextvars.Token[str | UUID | None]:
    """Bind *flow_id* as the ambient flow scope for the current async task / thread."""
    return _current_flow_id.set(flow_id)


def reset_current_flow_id(token: contextvars.Token[str | UUID | None]) -> None:
    """Restore the previous ambient flow scope."""
    _current_flow_id.reset(token)


_current_message_owner_id: contextvars.ContextVar[UUID | None] = contextvars.ContextVar("lfx_current_message_owner_id")


def get_current_message_owner_id() -> UUID | None:
    """Return the UUID owner of messages for the executing graph, if any."""
    return _current_message_owner_id.get(None)


def set_current_message_owner_id(owner_id: UUID | None) -> contextvars.Token[UUID | None]:
    """Bind the trusted graph principal used to stamp and query chat messages."""
    return _current_message_owner_id.set(owner_id)


def reset_current_message_owner_id(token: contextvars.Token[UUID | None]) -> None:
    """Restore the previous message owner scope."""
    _current_message_owner_id.reset(token)


_current_message_executor_id: contextvars.ContextVar[UUID | None] = contextvars.ContextVar(
    "lfx_current_message_executor_id"
)


def get_current_message_executor_id() -> UUID | None:
    """Return the graph's service or editor user for legacy owner hints."""
    return _current_message_executor_id.get(None)


def set_current_message_executor_id(executor_id: UUID | None) -> contextvars.Token[UUID | None]:
    """Bind the executing user's ID beside the effective message owner."""
    return _current_message_executor_id.set(executor_id)


def reset_current_message_executor_id(token: contextvars.Token[UUID | None]) -> None:
    """Restore the previous executing user scope."""
    _current_message_executor_id.reset(token)


_current_execution_principal: contextvars.ContextVar[ExecutionPrincipal | None] = contextvars.ContextVar(
    "lfx_current_message_execution_principal", default=None
)


def get_current_message_execution_principal() -> ExecutionPrincipal | None:
    """Return the trusted graph principal bound for the current component."""
    return _current_execution_principal.get()


def set_current_message_execution_principal(
    principal: ExecutionPrincipal | None,
) -> contextvars.Token[ExecutionPrincipal | None]:
    """Bind runtime principal provenance beside the message executor."""
    return _current_execution_principal.set(principal)


def reset_current_message_execution_principal(token: contextvars.Token[ExecutionPrincipal | None]) -> None:
    """Restore the enclosing graph's principal provenance."""
    _current_execution_principal.reset(token)


# Ambient "may this run persist chat memory?" flag. Bound per component execution
# (next to the flow-id scope) from ``graph.persist_messages`` so ``astore_message``
# can skip the DB write for anonymous serving requests, which must run ephemerally.
# Defaults True so every existing path — anything not opting out — persists exactly
# as before.
_messages_persist: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "lfx_messages_persist",
    default=True,
)


def should_persist_messages() -> bool:
    """Return whether the current run may persist chat memory (True outside a run)."""
    return _messages_persist.get()


def set_messages_persist(persist: bool) -> contextvars.Token[bool]:  # noqa: FBT001
    """Bind the message-persistence flag for the current async task / thread."""
    return _messages_persist.set(persist)


def reset_messages_persist(token: contextvars.Token[bool]) -> None:
    """Restore the previous message-persistence flag."""
    _messages_persist.reset(token)


# Checked at the storage read, not in components, so frozen saved component code is covered.
_evals_memory_isolated: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "lfx_evals_memory_isolated",
    default=False,
)


def is_evals_memory_isolated() -> bool:
    """Return whether stored chat-history reads are disabled for the current Evals row."""
    return _evals_memory_isolated.get()


def set_evals_memory_isolated(isolated: bool) -> contextvars.Token[bool]:  # noqa: FBT001
    """Bind the Evals memory-isolation flag for the current async task."""
    return _evals_memory_isolated.set(isolated)


def reset_evals_memory_isolated(token: contextvars.Token[bool]) -> None:
    """Restore the previous Evals memory-isolation flag."""
    _evals_memory_isolated.reset(token)


def _clean_identity(value: Any) -> str | UUID | None:
    """Return *value* unless it is missing or a placeholder ("None"/"null"/empty).

    ``PlaceholderGraph`` stringifies a missing user as ``"None"``, so a missing owner
    must read as *no owner*, not as a user literally named "None" (which would either
    over-filter retrieval to zero rows or mint a spurious namespace).
    """
    if value is None:
        return None
    cleaned = str(value).strip()
    if not cleaned or cleaned.lower() in {"none", "null"}:
        return None
    return value


def _identity_candidates(graph: Any) -> list[str | UUID]:
    """The graph's user ids in preference order: end user first, then executing user.

    ``graph.end_user_id`` is the serving-plane end-user identity (present only when a
    serving entry point set it); ``graph.user_id`` is the executing user — the service
    account on the serving plane, the human on the editor plane. Placeholder/empty
    values are dropped. Values are returned with their original type.
    """
    candidates: list[str | UUID] = []
    for attr in ("end_user_id", "user_id"):
        value = _clean_identity(getattr(graph, attr, None))
        if value is not None:
            candidates.append(value)
    return candidates


def resolve_effective_user_id(graph: Any) -> str | UUID | None:
    """The user id this run scopes non-DB per-user state to (e.g. agent file writes).

    Prefers the serving-plane end-user id, else the executing user id. Returns the raw
    value (an opaque header string need not be a UUID), or ``None`` when neither is a
    real id. Use :func:`resolve_message_owner_id` instead for the UUID-typed
    ``message.user_id`` column.
    """
    candidates = _identity_candidates(graph)
    return candidates[0] if candidates else None


def derive_message_owner_uuid(end_user_id: str | UUID) -> UUID:
    """The UUID a serving-plane end-user id maps to in ``message.user_id``.

    A UUID-shaped id is used directly (the gateway contract says the id is a UUID); an
    opaque non-UUID id is turned into a *stable* UUID via ``uuid5`` so per-user rows
    stay separated in the UUID-typed column even when a gateway sends a non-UUID id.
    The mapping is deterministic across processes and pods, so any consumer querying
    ``message.user_id`` by a raw end-user id (e.g. the Monitor API filter) must resolve
    it through this same function for the predicate to match the stored owner.
    """
    coerced = coerce_flow_id(end_user_id)
    return coerced if coerced is not None else uuid5(_END_USER_UUID_NAMESPACE, str(end_user_id))


def compute_virtual_flow_id(
    identifier: str | UUID,
    flow_id: UUID,
    *,
    principal_type: Literal["user", "client"] | None = None,
) -> UUID:
    """Compute a deterministic virtual flow ID for session/message isolation.

    Args:
        identifier: A unique identifier (user_id for authenticated users, client_id for anonymous).
        flow_id: The original flow ID.
        principal_type: Optional identity domain for public-flow callers. Authenticated
            user IDs and anonymous client IDs must never share a UUID namespace.

    Returns:
        A deterministic UUID v5 derived from the identifier and flow_id.
    """
    namespaced_identifier = f"{principal_type}:{identifier}" if principal_type else str(identifier)
    return uuid5(NAMESPACE_DNS, f"{namespaced_identifier}_{flow_id}")


def resolve_message_owner_id(graph: Any) -> UUID | None:
    """The UUID to stamp on / query ``message.user_id`` for this run (write == read).

    ``message.user_id`` is UUID-typed. The serving-plane end-user id wins when present:
    it is mapped to a stable UUID via :func:`derive_message_owner_uuid` (direct when
    UUID-shaped, deterministically derived otherwise) so per-user separation survives a
    non-UUID gateway id and never crashes the write or raises on retrieval. With no end
    user, the executing user owns messages except in the visitor's verified public
    history, where both build routes use the public message owner. Both the write path
    (``Component._store_message``) and the read path (``_safe_graph_user_id``) resolve
    through this one function so the stored owner and the retrieval predicate agree.
    """
    end_user = _clean_identity(getattr(graph, "end_user_id", None))
    if end_user is not None:
        return derive_message_owner_uuid(end_user)
    executor = coerce_flow_id(_clean_identity(getattr(graph, "user_id", None)))
    source = coerce_flow_id(getattr(graph, "source_flow_id", None))
    if source is not None and executor is not None:
        # Match the public playground's existing messages only in this visitor's
        # virtual flow. Execution, file access and job ownership still use graph.user_id.
        expected = compute_virtual_flow_id(executor, source, principal_type="user")
        if coerce_flow_id(getattr(graph, "flow_id", None)) == expected:
            from lfx.services.authorization import PUBLIC_ANONYMOUS_ACTOR_ID

            return PUBLIC_ANONYMOUS_ACTOR_ID
    return executor


def coerce_flow_id(flow_id: str | UUID | None) -> UUID | None:
    """Coerce an ambient ``flow_id`` (usually ``graph.flow_id``, a ``str``) to ``UUID``.

    Returns ``None`` when the value is missing or not a valid UUID (synthetic/test graph ids).
    Chat memory callers must fail closed rather than using an unscoped query then.
    """
    if flow_id is None or flow_id == "":
        return None
    if isinstance(flow_id, UUID):
        return flow_id
    try:
        return UUID(str(flow_id))
    except (ValueError, TypeError, AttributeError):
        return None
