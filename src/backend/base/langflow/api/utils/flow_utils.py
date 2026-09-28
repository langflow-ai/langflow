"""Flow graph building, cascade deletion, and public flow verification utilities."""

from __future__ import annotations

import re
import uuid
from typing import TYPE_CHECKING, Literal

from fastapi import HTTPException
from lfx.graph.graph.base import Graph
from lfx.log.logger import logger
from lfx.services.deps import session_scope
from lfx.utils.file_path_security import (
    FLOW_STORAGE_SCOPE_PREFIX,
    USER_STORAGE_SCOPE_PREFIX,
    is_valid_scope_name,
    storage_scope_id,
)
from sqlalchemy import delete
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from langflow.api.utils.execution_principal import stamp_execution_principal
from langflow.services.authorization.public_access import (
    PublicResourceAction,
    authorize_public_flow_access,
    public_execution_user,
)
from langflow.services.database.models.auth.authz import AuthzShare
from langflow.services.database.models.deployment.exceptions import (
    araise_if_deployment_guard_error_or_skip,
)
from langflow.services.database.models.deployment.guards import check_flow_has_deployed_versions
from langflow.services.database.models.flow.model import Flow, is_virtual_flow_id
from langflow.services.database.models.flow_operation import FlowOperation
from langflow.services.database.models.flow_operation.append_only import delete_history_rows
from langflow.services.database.models.flow_version.model import FlowVersion
from langflow.services.database.models.message.model import MessageTable
from langflow.services.database.models.session_memory.model import SessionMemoryStateTable
from langflow.services.database.models.traces.model import SpanTable, TraceTable
from langflow.services.database.models.transactions.model import TransactionTable
from langflow.services.database.models.trigger.model import Trigger
from langflow.services.database.models.user.model import User, UserRead
from langflow.services.database.models.vertex_builds.model import VertexBuildTable
from langflow.services.deletion_hooks import (
    RESOURCE_FLOW,
    VIA_CASCADE,
    VIA_ERASE,
    DeletionContext,
    run_post_deletion_after_commit,
    run_pre_deletion_hooks,
)
from langflow.services.triggers.cleanup import delete_triggers

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from lfx.services.authorization.base import ExecutionPrincipal

    from langflow.services.chat.service import ChatService
    from langflow.services.memory_base.flow_cleanup import FlowMemoryBaseCleanup


async def _get_flow_name(flow_id: uuid.UUID) -> str:
    async with session_scope() as session:
        flow = await session.get(Flow, flow_id)
        if flow is None:
            msg = f"Flow {flow_id} not found"
            raise ValueError(msg)
    return flow.name


async def get_authorized_legacy_flow_ids(flow_id: uuid.UUID | str) -> frozenset[str]:
    """Allow a raw flow namespace only when no user owns the same ID."""
    try:
        flow_uuid = flow_id if isinstance(flow_id, uuid.UUID) else uuid.UUID(str(flow_id))
    except (ValueError, AttributeError, TypeError):
        return frozenset()
    async with session_scope() as session:
        if await session.get(User, flow_uuid) is not None:
            return frozenset()
    return frozenset({str(flow_uuid)})


_file_scope_provider: Callable[[uuid.UUID | str, str], Awaitable[object]] | None = None


def register_file_scope_provider(provider: Callable[[uuid.UUID | str, str], Awaitable[object]] | None) -> None:
    """Install, or with ``None`` remove, the server's answer to "which extra storage scopes may this user read?".

    ``provider(flow_id, run_user_id)`` returns the typed scopes (for example ``user-<owner-id>``) a run by that
    user may address on top of its own, the flow's and any authorized legacy ones. With no provider every run
    keeps today's scopes, so OSS behavior is unchanged unless an extension registers one at startup.
    """
    global _file_scope_provider  # noqa: PLW0603 - explicit process-wide extension registration
    _file_scope_provider = provider


def _is_valid_extra_scope(scope: str) -> bool:
    """The same rule ``_scope_roots`` applies: the scope, and for ``user-<id>`` the id too, must name one folder."""
    if not is_valid_scope_name(scope):
        return False
    return not scope.startswith(USER_STORAGE_SCOPE_PREFIX) or is_valid_scope_name(storage_scope_id(scope))


async def get_authorized_extra_file_scopes(flow_id: uuid.UUID | str, user_id: object | None) -> frozenset[str]:
    """Ask the registered provider for this run's extra storage scopes; fail closed on any problem."""
    if _file_scope_provider is None or not user_id:
        return frozenset()
    try:
        answer = await _file_scope_provider(flow_id, str(user_id))
    except Exception:  # noqa: BLE001 - a provider fault must never widen access
        await logger.aexception("File scope provider failed for flow %s; granting no extra scopes", flow_id)
        return frozenset()
    if not isinstance(answer, (set, frozenset, list, tuple)):
        return frozenset()
    if not all(isinstance(item, str) for item in answer):
        return frozenset()
    scopes = frozenset(scope for scope in (item.strip() for item in answer) if scope)
    # One member that cannot name a storage folder makes the whole answer invalid: passing it on would fail every
    # file read of the run in restricted local-file mode, including the run's own.
    if not all(_is_valid_extra_scope(scope) for scope in scopes):
        await logger.awarning("File scope provider returned an invalid scope for flow %s; granting none", flow_id)
        return frozenset()
    return scopes


async def build_graph_from_data(flow_id: uuid.UUID | str, payload: dict, **kwargs):
    """Build and cache the graph.

    ``execution_principal`` (keyword) is the per-family identity that governs
    dependency/connection resolution. Callers that omit it leave the graph on
    ``ExecutionPrincipal.unknown()``, which fails closed for every connection.
    """
    # Get flow name
    if "flow_name" not in kwargs:
        flow_name = await _get_flow_name(flow_id if isinstance(flow_id, uuid.UUID) else uuid.UUID(flow_id))
    else:
        flow_name = kwargs["flow_name"]
    str_flow_id = str(flow_id)
    session_id = kwargs.get("session_id") or str_flow_id

    graph = Graph.from_payload(
        payload,
        str_flow_id,
        flow_name,
        kwargs.get("user_id"),
        authorized_legacy_flow_ids=await get_authorized_legacy_flow_ids(flow_id),
        authorized_extra_file_scopes=await get_authorized_extra_file_scopes(flow_id, kwargs.get("user_id")),
    )
    if (execution_principal := kwargs.get("execution_principal")) is not None:
        stamp_execution_principal(graph, execution_principal)
    for vertex_id in graph.has_session_id_vertices:
        vertex = graph.get_vertex(vertex_id)
        if vertex is None:
            msg = f"Vertex {vertex_id} not found"
            raise ValueError(msg)
        if not vertex.raw_params.get("session_id"):
            vertex.update_raw_params({"session_id": session_id}, overwrite=True)

    graph.session_id = session_id
    # Pin the caller's run_id before initialize_run so HITL resume reuses the pre-pause trace.
    if (caller_run_id := kwargs.get("run_id")) is not None:
        graph.set_run_id(caller_run_id)
    await graph.initialize_run()
    return graph


async def build_graph_from_db_no_cache(flow_id: uuid.UUID, session: AsyncSession, **kwargs):
    """Build and cache the graph."""
    flow: Flow | None = await session.get(Flow, flow_id)
    if not flow or not flow.data:
        msg = "Invalid flow ID"
        raise ValueError(msg)
    kwargs["user_id"] = kwargs.get("user_id") or str(flow.user_id)
    return await build_graph_from_data(flow_id, flow.data, flow_name=flow.name, **kwargs)


async def build_graph_from_db(flow_id: uuid.UUID, session: AsyncSession, chat_service: ChatService, **kwargs):
    graph = await build_graph_from_db_no_cache(flow_id=flow_id, session=session, **kwargs)
    await chat_service.set_cache(str(flow_id), graph)
    return graph


async def build_and_cache_graph_from_data(
    flow_id: uuid.UUID | str,
    chat_service: ChatService,
    graph_data: dict,
    *,
    user_id: str | None = None,
    execution_principal: ExecutionPrincipal | None = None,
):  # -> Graph | Any:
    """Build and cache the graph.

    This is the Playground's primary build seam, so it carries the same
    ``execution_principal`` contract as ``build_graph_from_data``.
    ``user_id`` records the caller on the graph for component initialization.
    """
    # Convert flow_id to str if it's UUID
    str_flow_id = str(flow_id) if isinstance(flow_id, uuid.UUID) else flow_id
    graph = Graph.from_payload(
        graph_data,
        str_flow_id,
        user_id=user_id,
        authorized_legacy_flow_ids=await get_authorized_legacy_flow_ids(flow_id),
        authorized_extra_file_scopes=await get_authorized_extra_file_scopes(flow_id, user_id),
    )
    if execution_principal is not None:
        stamp_execution_principal(graph, execution_principal)
    await chat_service.set_cache(str_flow_id, graph)
    return graph


async def begin_flow_deletion_transaction(session: AsyncSession) -> None:
    """Keep a SQLite deletion savepoint inside a physical, rollback-capable transaction."""
    if session.get_bind().dialect.name == "sqlite":
        # SQLAlchemy can have an outer transaction object even though SQLite's
        # legacy driver has not begun one. A deferred BEGIN keeps RELEASE from
        # committing the deletion while retaining SQLite's writer retry behavior.
        connection = await session.connection()
        driver_connection = (await connection.get_raw_connection()).driver_connection
        if not driver_connection.in_transaction:
            await connection.exec_driver_sql("BEGIN")


async def prepare_flow_deletion(session: AsyncSession, flow_id: uuid.UUID, *, via: str) -> DeletionContext | None:
    """Run a flow's guard before its row or dependent data changes."""
    flow = await session.get(Flow, flow_id)
    if flow is None:
        return None
    context = DeletionContext(
        resource=RESOURCE_FLOW,
        resource_id=flow_id,
        owner_id=flow.user_id,
        name=flow.name,
        via=via,
        session=session,
        extra={"project_id": flow.folder_id},
    )
    await run_pre_deletion_hooks(context)
    return context


async def cascade_delete_flow(
    session: AsyncSession,
    flow_id: uuid.UUID,
    *,
    memory_base_cleanups: list[FlowMemoryBaseCleanup] | None = None,
    via: str = VIA_CASCADE,
    prepared: DeletionContext | None = None,
) -> bool:
    """Delete a flow and its related rows, returning whether the flow was removed.

    When supplied, ``memory_base_cleanups`` collects the external-resource handles
    for the flow's Memory Bases. The caller must pass those handles to
    :func:`~langflow.services.memory_base.flow_cleanup.finalize_flow_memory_base_cleanup`
    only after the transaction commits, and discard them if it rolls back.
    """
    if is_virtual_flow_id(flow_id):
        # Deleting a colliding Flow would also cascade through database foreign keys.
        raise HTTPException(status_code=400, detail="UUID5 flow IDs are reserved for public execution histories.")
    # Imported lazily so this module (loaded early, via ``api.utils``) stays free
    # of the memory-base service import chain.
    from langflow.services.evaluations.cleanup import detach_flow as detach_flow_from_evaluations
    from langflow.services.knowledge_base_storage.runtime import StorageUnavailableError
    from langflow.services.memory_base.flow_cleanup import purge_flow_memory_bases

    try:
        await check_flow_has_deployed_versions(session, flow_id=flow_id)
        deleted_flow = prepared or await prepare_flow_deletion(session, flow_id, via=via)
        # Reclaim the flow's Memory Bases first: this drops the message_ingestion_record
        # rows that reference this flow's messages, so the MessageTable delete below
        # cannot trip an FK constraint. Returns handles for the post-commit external
        # teardown of remote collections + local KB directories.
        flow_memory_base_cleanups = await purge_flow_memory_bases(
            session, flow_id, via=VIA_ERASE if via == VIA_ERASE else VIA_CASCADE
        )
        # Remove trigger pins before versions, and payloads even when SQLite
        # foreign-key enforcement is disabled.
        trigger_ids = (await session.exec(select(Trigger.id).where(Trigger.flow_id == flow_id))).all()
        await delete_triggers(session, trigger_ids=trigger_ids)
        # TODO: Verify if deleting messages is safe in terms of session id relevance
        # If we delete messages directly, rather than setting flow_id to null,
        # it might cause unexpected behaviors because the session id could still be
        # used elsewhere to search for these messages.
        await session.exec(delete(MessageTable).where(MessageTable.flow_id == flow_id))
        await session.exec(delete(SessionMemoryStateTable).where(col(SessionMemoryStateTable.flow_id) == flow_id))
        await session.exec(delete(TransactionTable).where(TransactionTable.flow_id == flow_id))
        await session.exec(delete(VertexBuildTable).where(VertexBuildTable.flow_id == flow_id))
        await detach_flow_from_evaluations(session, flow_id)
        # Explicit delete despite FK CASCADE -- SQLite doesn't enforce FK cascades
        # by default (requires PRAGMA foreign_keys = ON), and this function follows
        # the existing pattern of explicitly deleting all child records.
        await session.exec(delete(FlowVersion).where(FlowVersion.flow_id == flow_id))
        # SQLite does not enforce cascades without PRAGMA foreign_keys, so remove spans first.
        trace_ids = select(TraceTable.id).where(TraceTable.flow_id == flow_id)
        await session.exec(
            delete(SpanTable).where(col(SpanTable.trace_id).in_(trace_ids)).execution_options(synchronize_session=False)
        )
        await session.exec(delete(TraceTable).where(TraceTable.flow_id == flow_id))
        # authz_share is polymorphic over resource_type/resource_id with no
        # FK, so DB cascades cannot remove stale share rows when the flow is
        # deleted. Clean them up here so a deleted flow's grants do not
        # silently survive — that would let an authorization plugin keep
        # honoring share rows that point at a tombstoned resource.
        await session.exec(
            delete(AuthzShare).where(AuthzShare.resource_type == "flow").where(AuthzShare.resource_id == flow_id)
        )
        result = await session.exec(delete(Flow).where(Flow.id == flow_id))
        # History rows go after the flow: their append-only trigger admits a
        # delete only once the flow is gone. PostgreSQL's cascade has already
        # removed them; SQLite runs without foreign keys and needs it explicit.
        await delete_history_rows(session, delete(FlowOperation).where(FlowOperation.flow_id == flow_id))
    except StorageUnavailableError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as e:
        await araise_if_deployment_guard_error_or_skip(
            e,
            log_message=f"op=cascade_delete_flow flow_id={flow_id}",
        )
        msg = f"Unable to cascade delete flow: {flow_id}"
        raise RuntimeError(msg, e) from e
    if memory_base_cleanups is not None:
        memory_base_cleanups.extend(flow_memory_base_cleanups)
    if result.rowcount == 1 and deleted_flow is not None:
        # Every flow deletion funnels through here, so this is where a plugin learns that one is gone (once the
        # caller's transaction commits). The shares above are removed here; what the plugin built on them is its own.
        run_post_deletion_after_commit(session, deleted_flow)
    return result.rowcount == 1


# Public flow file paths must be ``flow-{source_flow_id}/{basename}`` (or legacy
# ``{source_flow_id}/{basename}``) — uploads under that namespace are the only
# legitimate inputs for an unauthenticated build. Anything else is a probe at
# the arbitrary-file-read class of bug (GHSA-rcjh-r59h-gq37).
_PUBLIC_FILE_PATH_RE = re.compile(
    rf"^(?:{re.escape(FLOW_STORAGE_SCOPE_PREFIX)})?"
    r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})/([^/\\]+)$"
)
_PUBLIC_FILE_REJECTED_SUBSTRINGS = ("\x00", "..", "\\")


def validate_public_files(files: list[str] | None, source_flow_id: uuid.UUID) -> None:
    """Reject file references outside ``flow-{source_flow_id}/`` or legacy ``{source_flow_id}/``.

    Mitigates GHSA-rcjh-r59h-gq37: an unauthenticated build must not be
    able to address files outside its own flow's storage namespace.
    Called from any endpoint that accepts caller-supplied file references
    under a public-access boundary.
    """
    if not files:
        return
    expected_flow_id = str(source_flow_id)
    for entry in files:
        if not isinstance(entry, str) or not entry:
            raise HTTPException(status_code=400, detail="Invalid file entry")
        if any(token in entry for token in _PUBLIC_FILE_REJECTED_SUBSTRINGS):
            raise HTTPException(status_code=400, detail="Invalid file path")
        match = _PUBLIC_FILE_PATH_RE.match(entry)
        if not match:
            raise HTTPException(status_code=400, detail="Invalid file path format")
        flow_id_segment, basename = match.group(1), match.group(2)
        if flow_id_segment != expected_flow_id:
            raise HTTPException(status_code=400, detail="File not in this flow's namespace")
        if basename in (".", ".."):
            raise HTTPException(status_code=400, detail="Invalid filename")


def compute_virtual_flow_id(
    identifier: str | uuid.UUID,
    flow_id: uuid.UUID,
    *,
    principal_type: Literal["user", "client"] | None = None,
) -> uuid.UUID:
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
    return uuid.uuid5(uuid.NAMESPACE_DNS, f"{namespaced_identifier}_{flow_id}")


def scope_session_to_namespace(session: str | None, namespace: str) -> str | None:
    """Wrap a caller-supplied session ID under a (client_id, flow_id) namespace.

    Mitigates CVE-2026-33017: an unauthenticated public-flow caller cannot
    address a session that lives outside its own namespace through a Memory
    component, regardless of whether the caller supplies a non-empty,
    pre-prefixed, or empty string.

    Returns ``None`` unchanged. Returns the value unchanged when it equals the
    namespace or already starts with ``f"{namespace}:"``. Otherwise prefixes
    it -- including the empty-string case, which becomes ``f"{namespace}:"``.
    """
    if session is None:
        return session
    prefix = f"{namespace}:"
    if session == namespace or session.startswith(prefix):
        return session
    return f"{prefix}{session}"


async def verify_public_flow_and_get_user(
    flow_id: uuid.UUID,
    client_id: str | None,
    authenticated_user_id: uuid.UUID | None = None,
    request_host: str | None = None,
) -> tuple[UserRead, uuid.UUID]:
    """Verify a public flow request and generate a deterministic flow ID.

    This utility function:
    1. Checks that a client_id cookie or authenticated_user_id is provided
    2. Verifies an explicit or compatibility-derived PUBLIC grant
    3. Creates a deterministic UUID based on the identifier and original flow_id
    4. Returns the stable non-user execution principal

    When an authenticated_user_id is provided, it takes precedence over client_id
    for UUID v5 generation. This enables DB-persisted sessions for logged-in users
    on the shareable playground.

    Args:
        flow_id: The original flow ID to verify
        client_id: The client ID from the request cookie
        authenticated_user_id: The authenticated user's ID (takes precedence over client_id)
        request_host: Trusted request hostname supplied to the tenant-resolution plugin seam.

    Returns:
        tuple: (anonymous execution principal, deterministic flow ID for tracking)

    Raises:
        HTTPException:
            - 400 if neither client_id nor authenticated_user_id is provided
            - 404 if the flow or its direct-link grant is unavailable
    """
    if not client_id and not authenticated_user_id:
        raise HTTPException(status_code=400, detail="No client_id cookie found")

    # Load only the exact direct-link resource; this path never enumerates flows.
    async with session_scope() as session:
        flow = (await session.exec(select(Flow).where(Flow.id == flow_id))).first()
        if flow is None:
            raise HTTPException(status_code=404, detail="Flow not found")
        await authorize_public_flow_access(
            flow=flow,
            action=PublicResourceAction.EXECUTE,
            request_host=request_host,
            session=session,
        )

    # Use authenticated user_id for deterministic UUID when available, otherwise client_id.
    # Keep the branches explicit so identifier is non-optional at the UUID boundary.
    if authenticated_user_id is not None:
        identifier = str(authenticated_user_id)
        principal_type: Literal["user", "client"] = "user"
    else:
        if client_id is None:
            raise HTTPException(status_code=400, detail="No client_id cookie found")
        identifier = client_id
        principal_type = "client"
    new_flow_id = compute_virtual_flow_id(identifier, flow_id, principal_type=principal_type)

    return public_execution_user(), new_flow_id
