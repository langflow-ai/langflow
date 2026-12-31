from pathlib import Path, PureWindowsPath
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from fastapi_pagination import Page, Params
from fastapi_pagination.ext.sqlmodel import apaginate
from lfx.utils.file_path_security import LocalFileAccessError, enforce_local_file_access, enforce_storage_key_scope
from sqlalchemy import case
from sqlalchemy.orm.exc import StaleDataError
from sqlmodel import col, delete, func, select

from langflow.api.utils import DbSession, custom_params
from langflow.api.utils.flow_utils import compute_virtual_flow_id
from langflow.schema.message import MessageResponse
from langflow.services.auth.utils import get_current_active_superuser, get_current_active_user
from langflow.services.authorization import FlowAction, ensure_flow_permission
from langflow.services.authorization.fetch import authorized_or_owner_scoped
from langflow.services.database.models.flow.model import Flow, is_virtual_flow_id, persisted_flow_history_filter
from langflow.services.database.models.message.crud import (
    delete_messages_for_user,
    delete_messages_for_user_by_session,
    get_message_for_user,
    get_messages_for_user_by_session,
)
from langflow.services.database.models.message.model import (
    ALLOWED_MESSAGE_ORDER_FIELDS,
    MessageRead,
    MessageTable,
    MessageUpdate,
)
from langflow.services.database.models.transactions.crud import transform_transaction_table_for_logs
from langflow.services.database.models.transactions.model import TransactionLogsResponse, TransactionTable
from langflow.services.database.models.user.model import User
from langflow.services.database.models.vertex_builds.crud import (
    delete_vertex_builds_by_flow_id,
    get_vertex_builds_by_flow_id,
)
from langflow.services.database.models.vertex_builds.model import VertexBuildMapModel
from langflow.services.deps import get_memory_base_service, get_settings_service, get_tracing_service
from langflow.services.knowledge_base_storage.runtime import StorageUnavailableError
from langflow.services.memory_base.ingestion import session_storage_operation
from langflow.services.tracing.langfuse import (
    delete_feedback_score,
    langfuse_is_configured,
    normalize_langfuse_trace_id,
    sync_feedback_score,
)

router = APIRouter(prefix="/monitor", tags=["Monitor"])

MESSAGE_UPDATE_FAILED = "Could not update the message."


def _preserve_server_session_source(db_message: MessageTable, message_dict: dict) -> None:
    """Keep the persisted session source outside client-controlled message edits."""
    requested_metadata = message_dict.get("session_metadata")
    if not isinstance(requested_metadata, dict):
        return

    existing_metadata = db_message.session_metadata
    if isinstance(existing_metadata, dict) and existing_metadata.get("source") is not None:
        requested_metadata["source"] = existing_metadata["source"]
    else:
        requested_metadata.pop("source", None)


def _validate_message_attachment_scopes(files: list[str] | None, scope_ids: tuple[object, ...]) -> None:
    """Keep edited attachments inside the authenticated user's message storage namespaces."""
    scopes = tuple(scope for scope in scope_ids if scope is not None)
    try:
        for attachment in files or ():
            file = attachment
            path = Path(file)
            if ".." in file.replace("\\", "/").split("/"):
                msg = "Message attachments cannot contain parent traversal."
                raise LocalFileAccessError(msg)
            if path.is_absolute():
                settings = get_settings_service().settings
                if settings.storage_type == "s3":
                    msg = "Object-storage attachments must use uploaded-file keys."
                    raise LocalFileAccessError(msg)
                # Normal component execution stores resolved local paths. Retain those
                # references on edits, but authorize them against trusted route scopes.
                resolved = enforce_local_file_access(path, scope_ids=scopes)
                file = resolved.relative_to(Path(settings.config_dir).resolve()).as_posix()
            elif PureWindowsPath(file).drive:
                msg = "Message attachments must use uploaded-file keys."
                raise LocalFileAccessError(msg)
            enforce_storage_key_scope(file, scopes)
    except (ValueError, OSError) as exc:
        raise HTTPException(
            status_code=400, detail="Message attachment is outside the permitted storage scope."
        ) from exc


# Message-history reads must never return an entire table: the editor polls
# this endpoint every few seconds, so an unbounded default serializes the full
# history on every request and freezes the UI on flows with large histories
# (issue #15023). The session-list endpoints share the bounds for the same
# reason (issue #15463). Values match the list-endpoint defaults used by the
# authz routers (_LIST_DEFAULT_LIMIT / _LIST_MAX_LIMIT).
_MESSAGES_DEFAULT_LIMIT = 100
_MESSAGES_MAX_LIMIT = 200


def _session_source_column():
    source = col(MessageTable.session_metadata)["source"].as_string()
    return func.max(case((source == "api", 2), (source == "playground", 1), else_=0)).label("source")


def _paged_session_ids_stmt(stmt, *, limit: int | None, offset: int | None):
    """Group a session_id select into distinct sessions, newest activity first, and page it.

    A flow can hold ~10k sessions and the editor lists them on load, so the list
    must be bounded (issue #15463). Ordering by latest message (not first) keeps
    active sessions on the first page; session_id breaks timestamp ties so
    offset paging is stable.
    """
    effective_limit = _MESSAGES_DEFAULT_LIMIT if not limit else min(limit, _MESSAGES_MAX_LIMIT)
    return (
        stmt.where(col(MessageTable.session_id).isnot(None))
        .group_by(MessageTable.session_id)
        .order_by(func.max(MessageTable.timestamp).desc(), col(MessageTable.session_id).desc())
        .offset(offset or 0)
        .limit(effective_limit)
    )


def _sorted_for_display(messages: list[MessageTable], *, order_by: str | None, descending: bool) -> list[MessageTable]:
    """Re-order an already-bounded window into the caller's requested display order."""
    if not order_by:
        return messages
    if order_by == "timestamp":
        return messages if descending else messages[::-1]
    # Text is nullable in storage; preserve stable ordering within equal values.
    return sorted(
        messages,
        key=lambda message: (getattr(message, order_by) is None, getattr(message, order_by) or ""),
        reverse=descending,
    )


def _message_history_response(message: MessageTable) -> MessageResponse:
    """Represent legacy NULL text as empty text in the existing response schema."""
    if message.text is None:
        return MessageResponse.model_validate(message.model_dump() | {"text": ""})
    return MessageResponse.model_validate(message, from_attributes=True)


def _message_update_response(message: MessageTable) -> MessageRead:
    """Represent legacy NULL text in update responses without changing storage."""
    if message.text is None:
        return MessageRead.model_validate(message.model_dump() | {"text": ""})
    return MessageRead.model_validate(message, from_attributes=True)


async def _log_message_update_failure(error: Exception) -> None:
    from lfx.log.logger import logger

    await logger.aerror("Message update failed", error_type=type(error).__name__)


@router.get("/job_queue", dependencies=[Depends(get_current_active_superuser)])
async def job_queue_metrics() -> dict:
    """Return a snapshot of job-queue observability metrics.

    For the in-memory backend this exposes only ``backend`` and ``active_jobs``.
    For the Redis backend the snapshot also includes bridge counts, consumer
    wrappers, cancel-dispatcher liveness, and the cancel-stats counters
    (``published`` / ``marker_hit`` / ``dispatched_owned`` /
    ``dispatched_foreign`` / ``publish_errors`` / ``dispatcher_reconnects`` /
    ``polling_watchdog_kills`` / ``activity_touch_errors`` /
    ``activity_get_errors`` / ``activity_parse_errors`` /
    ``dispatcher_internal_errors``). ``dispatcher_reconnects`` tracks explicit
    dispatcher-loop retries and redis-py transparent pubsub reconnect callbacks.

    Restricted to superusers because the snapshot exposes process-wide tenant
    activity (live job counts, cancel rates) — useful for ops, sensitive in
    multi-tenant deployments.
    """
    from langflow.services.deps import get_queue_service

    return get_queue_service().metrics_snapshot()


def _get_positive_feedback_value(db_message: MessageTable) -> bool | None:
    properties = db_message.properties
    if hasattr(properties, "positive_feedback"):
        return properties.positive_feedback
    if isinstance(properties, dict):
        return properties.get("positive_feedback")
    return None


def _resolve_langfuse_trace_id(db_message: MessageTable) -> str | None:
    session_metadata = db_message.session_metadata or {}
    if isinstance(session_metadata, dict):
        return normalize_langfuse_trace_id(session_metadata.get("langfuse_trace_id"))
    return None


def _langfuse_feedback_sync_enabled() -> bool:
    """Check both the global tracing kill switch and Langfuse credentials.

    Used to gate background tasks so we don't enqueue work that would
    silently no-op when tracing is deactivated or Langfuse is unconfigured.
    """
    tracing_service = get_tracing_service()
    if tracing_service.deactivated:
        return False
    return langfuse_is_configured()


async def _ensure_flow_action_or_404(
    session: DbSession,
    *,
    flow_id: UUID,
    user: User,
    action: FlowAction,
) -> Flow | None:
    """Load a flow (share-aware), enforce permission, return None if missing."""
    if is_virtual_flow_id(flow_id):
        return None
    flow = await authorized_or_owner_scoped(
        session,
        Flow,
        id_column=Flow.id,
        resource_id=flow_id,
        owner_column=Flow.user_id,
        owner_id=user.id,
    )
    if flow is None:
        return None
    await ensure_flow_permission(
        user,
        action,
        flow_id=flow.id,
        flow_user_id=flow.user_id,
        workspace_id=getattr(flow, "workspace_id", None),
        folder_id=getattr(flow, "folder_id", None),
    )
    return flow


async def _purge_memory_base_session_data(user_id: UUID, session_ids: list[str], *, db=None) -> None:
    """Purge vectors before committing message deletion, preserving retry on failure."""
    if session_ids:
        await get_memory_base_service().purge_session_data(user_id=user_id, session_ids=session_ids, db=db)


@router.get("/builds", dependencies=[Depends(get_current_active_user)])
async def get_vertex_builds(
    flow_id: Annotated[UUID, Query()],
    session: DbSession,
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> VertexBuildMapModel:
    try:
        # Ownership is enforced in the data access layer.
        # Foreign flow IDs intentionally resolve to an empty payload (200)
        # to avoid leaking whether the target flow exists.
        flow = await _ensure_flow_action_or_404(session, flow_id=flow_id, user=current_user, action=FlowAction.READ)
        if flow is None:
            return VertexBuildMapModel.from_list_of_dicts([])
        vertex_builds = await get_vertex_builds_by_flow_id(session, flow_id, user_id=flow.user_id)
        return VertexBuildMapModel.from_list_of_dicts(vertex_builds)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.delete("/builds", status_code=204, dependencies=[Depends(get_current_active_user)])
async def delete_vertex_builds(
    flow_id: Annotated[UUID, Query()],
    session: DbSession,
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> None:
    try:
        # Keep endpoint idempotent while preventing cross-user deletion.
        flow = await _ensure_flow_action_or_404(session, flow_id=flow_id, user=current_user, action=FlowAction.WRITE)
        if flow is None:
            return
        await delete_vertex_builds_by_flow_id(session, flow_id, user_id=flow.user_id)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/messages/sessions")
async def get_message_sessions(
    session: DbSession,
    current_user: Annotated[User, Depends(get_current_active_user)],
    flow_id: Annotated[UUID | None, Query()] = None,
    limit: Annotated[int | None, Query(ge=0)] = None,
    offset: Annotated[int | None, Query(ge=0)] = None,
    include_source: Annotated[bool, Query()] = False,  # noqa: FBT002
) -> list[str] | list[dict[str, str | None]]:
    """List message sessions, optionally including server-recorded source metadata."""

    def format_sessions(session_rows):
        if not include_source:
            return list(session_rows)
        return [{"id": row[0], "source": {2: "api", 1: "playground"}.get(row[1])} for row in session_rows]

    try:
        # When a flow_id is provided, gate on flow READ permission so a viewer
        # without flow access cannot enumerate sessions. The bulk path
        # (flow_id is None) keeps the user-scoped JOIN — share-aware listing
        # across all visible flows is an plugin optimisation.
        if flow_id is not None:
            flow = await _ensure_flow_action_or_404(session, flow_id=flow_id, user=current_user, action=FlowAction.READ)
            if flow is None:
                return []
            if include_source:
                stmt = select(MessageTable.session_id, _session_source_column())
            else:
                stmt = select(MessageTable.session_id)
            stmt = stmt.where(col(MessageTable.flow_id) == flow_id)
            stmt = stmt.where(~col(MessageTable.session_id).startswith("agentic_"))
            session_ids = await session.exec(_paged_session_ids_stmt(stmt, limit=limit, offset=offset))
            return format_sessions(session_ids)

        if include_source:
            stmt = select(MessageTable.session_id, _session_source_column())
        else:
            stmt = select(MessageTable.session_id)
        stmt = stmt.join(Flow, col(MessageTable.flow_id) == col(Flow.id))
        stmt = stmt.where(~col(MessageTable.session_id).startswith("agentic_"))
        stmt = stmt.where(col(Flow.user_id) == current_user.id, persisted_flow_history_filter())

        session_ids = await session.exec(_paged_session_ids_stmt(stmt, limit=limit, offset=offset))
        return format_sessions(session_ids)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/messages")
async def get_messages(
    session: DbSession,
    current_user: Annotated[User, Depends(get_current_active_user)],
    flow_id: Annotated[UUID | None, Query()] = None,
    session_id: Annotated[str | None, Query()] = None,
    end_user_id: Annotated[str | None, Query()] = None,
    sender: Annotated[str | None, Query()] = None,
    sender_name: Annotated[str | None, Query()] = None,
    order_by: Annotated[str | None, Query()] = "timestamp",
    order: Annotated[str, Query()] = "ASC",
    limit: Annotated[int | None, Query(ge=0)] = None,
    offset: Annotated[int | None, Query(ge=0)] = None,
) -> list[MessageResponse]:
    try:
        # When a flow_id is provided, gate on flow READ permission first; the
        # share-aware path lets a non-owner with a read grant see the flow's
        # messages.
        if flow_id is not None:
            flow = await _ensure_flow_action_or_404(session, flow_id=flow_id, user=current_user, action=FlowAction.READ)
            if flow is None:
                return []

        # Use JOIN instead of subquery for better performance
        stmt = select(MessageTable)
        stmt = stmt.join(Flow, MessageTable.flow_id == Flow.id).where(persisted_flow_history_filter())
        if flow_id is None:
            stmt = stmt.where(Flow.user_id == current_user.id)

        if flow_id:
            stmt = stmt.where(MessageTable.flow_id == flow_id)
        if session_id:
            from urllib.parse import unquote

            decoded_session_id = unquote(session_id)
            stmt = stmt.where(MessageTable.session_id == decoded_session_id)
        if end_user_id:
            # Serving-plane: pull one end user's messages by the indexed owner column. Derive the
            # raw id to the same UUID the write stamped (D6 / resolve_message_owner_id) so the
            # predicate matches. Optional + off by default -> existing callers are unchanged (BC).
            from lfx.memory.flow_context import derive_message_owner_uuid

            stmt = stmt.where(MessageTable.user_id == derive_message_owner_uuid(end_user_id))
        if sender:
            stmt = stmt.where(MessageTable.sender == sender)
        if sender_name:
            stmt = stmt.where(MessageTable.sender_name == sender_name)
        normalized_order = order.upper()
        if normalized_order not in {"ASC", "DESC"}:
            raise HTTPException(status_code=400, detail=f"Invalid order direction: {order}")
        if order_by and order_by not in ALLOWED_MESSAGE_ORDER_FIELDS:
            raise HTTPException(status_code=400, detail=f"Invalid order_by field: {order_by}")
        # Always select the newest window by timestamp DESC (anchored at the most
        # recent row): the editor polls with flow_id only, and an unbounded default
        # serializes the whole history on every poll (issue #15023). Selecting by
        # timestamp keeps offset paging aligned with history age even when the
        # caller sorts by a non-timestamp field. A falsy limit (None/0) falls back
        # to the default, matching the previous `if limit:` behavior where 0 meant
        # "no limit".
        effective_limit = _MESSAGES_DEFAULT_LIMIT if not limit else min(limit, _MESSAGES_MAX_LIMIT)
        stmt = stmt.order_by(col(MessageTable.timestamp).desc(), col(MessageTable.id).desc())
        if offset:
            stmt = stmt.offset(offset)
        stmt = stmt.limit(effective_limit)
        window = list(await session.exec(stmt))
        window = _sorted_for_display(window, order_by=order_by, descending=normalized_order == "DESC")
        return [_message_history_response(message) for message in window]
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.delete("/messages", status_code=204, dependencies=[Depends(get_current_active_user)])
async def delete_messages(
    message_ids: list[UUID],
    session: DbSession,
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> None:
    """Delete authorized messages after fencing associated Memory storage and tracking data."""
    try:
        # Ownership guard lives in the CRUD layer: only messages belonging to
        # current_user are selected and deleted; foreign IDs are ignored.
        #
        # Practical effect:
        # - Mixed lists (owned + foreign IDs) only delete owned rows.
        # - Pure foreign lists keep endpoint idempotent with 204 and no changes.
        owned_sessions = list(
            await session.exec(
                select(MessageTable.session_id)
                .distinct()
                .join(Flow, MessageTable.flow_id == Flow.id)
                .where(Flow.user_id == current_user.id)
                .where(col(MessageTable.id).in_(message_ids))
                .where(col(MessageTable.session_id).isnot(None))
            )
        )
        async with session_storage_operation(user_id=current_user.id, session_ids=owned_sessions):
            await delete_messages_for_user(session, current_user.id, message_ids)
            await session.commit()
    except StorageUnavailableError as e:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.put("/messages/{message_id}", dependencies=[Depends(get_current_active_user)], response_model=MessageRead)
async def update_message(
    message_id: UUID,
    message: MessageUpdate,
    session: DbSession,
    background_tasks: BackgroundTasks,
    current_user: Annotated[User, Depends(get_current_active_user)],
):
    """Update an owned message after authorizing its flow and attachment namespaces."""
    # Rollback expires ORM state, so keep the ownership key as a stable scalar
    # for the post-race lookup.
    current_user_id = current_user.id
    try:
        # Fetch is scoped by user ownership. A foreign message ID resolves to
        # None so callers receive the same 404 as a non-existent message.
        # This avoids leaking whether another user's message exists.
        db_message = await get_message_for_user(session, current_user_id, message_id)
    except Exception as e:
        await _log_message_update_failure(e)
        raise HTTPException(status_code=500, detail=MESSAGE_UPDATE_FAILED) from e

    if not db_message:
        # Intentionally return 404 for both "not found" and "not owned".
        raise HTTPException(status_code=404, detail="Message not found")

    # Bind the parent flow's authorization to message writes so a viewer-role
    # user cannot edit messages on a flow they only have READ on.
    if db_message.flow_id is not None:
        db_flow = await _ensure_flow_action_or_404(
            session, flow_id=db_message.flow_id, user=current_user, action=FlowAction.WRITE
        )
        if db_flow is None:
            raise HTTPException(status_code=404, detail="Message not found")

    _validate_message_attachment_scopes(message.files, (current_user.id, db_message.flow_id))

    try:
        previous_positive_feedback = _get_positive_feedback_value(db_message)
        message_dict = message.model_dump(exclude_unset=True, exclude_none=True)
        if "text" in message_dict and message_dict["text"] != db_message.text:
            # Keep edit flag consistent for UI/audit consumers when content changes.
            message_dict["edit"] = True
        _preserve_server_session_source(db_message, message_dict)
        db_message.sqlmodel_update(message_dict)
        session.add(db_message)
        await session.flush()
        await session.refresh(db_message)
    except StaleDataError as e:
        # A flow/session cleanup can delete the row after the ownership lookup.
        # Recover the failed transaction, then re-check through the same
        # owner-scoped query so missing and foreign IDs remain indistinguishable.
        try:
            await session.rollback()
            current_db_message = await get_message_for_user(session, current_user_id, message_id)
        except Exception as recheck_error:
            await _log_message_update_failure(recheck_error)
            raise HTTPException(status_code=500, detail=MESSAGE_UPDATE_FAILED) from recheck_error
        if current_db_message is None:
            raise HTTPException(status_code=404, detail="Message not found") from e
        await _log_message_update_failure(e)
        raise HTTPException(status_code=500, detail=MESSAGE_UPDATE_FAILED) from e
    except Exception as e:
        await _log_message_update_failure(e)
        raise HTTPException(status_code=500, detail=MESSAGE_UPDATE_FAILED) from e

    current_positive_feedback = _get_positive_feedback_value(db_message)
    langfuse_trace_id = _resolve_langfuse_trace_id(db_message)
    if (
        current_positive_feedback != previous_positive_feedback
        and langfuse_trace_id
        and _langfuse_feedback_sync_enabled()
    ):
        if current_positive_feedback is None:
            background_tasks.add_task(
                delete_feedback_score,
                message_id=db_message.id,
            )
        else:
            background_tasks.add_task(
                sync_feedback_score,
                message_id=db_message.id,
                trace_id=langfuse_trace_id,
                session_id=db_message.session_id,
                flow_id=db_message.flow_id,
                sender=db_message.sender,
                positive_feedback=current_positive_feedback,
            )
    return _message_update_response(db_message)


@router.patch(
    "/messages/session/{old_session_id}",
    dependencies=[Depends(get_current_active_user)],
)
async def update_session_id(
    old_session_id: str,
    new_session_id: Annotated[str, Query(..., description="The new session ID to update to")],
    session: DbSession,
    current_user: Annotated[User, Depends(get_current_active_user)],
) -> list[MessageResponse]:
    try:
        # Session updates are ownership-scoped to prevent session hijacking
        # across users that might share or guess a session_id value.
        # This endpoint is sensitive because a single call can move many rows.
        messages = await get_messages_for_user_by_session(session, current_user.id, old_session_id)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

    if not messages:
        # Same response for "session does not exist" and "session exists but is foreign".
        raise HTTPException(status_code=404, detail="No messages found with the given session ID")

    try:
        # Update all messages with the new session ID
        for message in messages:
            message.session_id = new_session_id

        session.add_all(messages)

        await session.flush()
        message_responses = []
        for message in messages:
            await session.refresh(message)
            message_responses.append(MessageResponse.model_validate(message, from_attributes=True))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

    return message_responses


@router.delete("/messages/session/{session_id}", status_code=204, dependencies=[Depends(get_current_active_user)])
async def delete_messages_session(
    session_id: str,
    session: DbSession,
    current_user: Annotated[User, Depends(get_current_active_user)],
):
    """Delete messages for a single session.

    Only deletes messages from sessions belonging to flows owned by the current user.
    """
    try:
        # Memory tracking is owner-scoped independently of message rows. It
        # must still be purged when the last message was deleted earlier.
        owned_sessions = [session_id]
        async with session_storage_operation(user_id=current_user.id, session_ids=owned_sessions):
            await _purge_memory_base_session_data(current_user.id, owned_sessions, db=session)
            await delete_messages_for_user_by_session(session, current_user.id, session_id)
            await session.commit()
    except StorageUnavailableError as e:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(e)) from e
    except Exception as e:
        await session.rollback()
        raise HTTPException(status_code=500, detail=str(e)) from e

    return {"message": "Messages deleted successfully"}


@router.delete("/messages/sessions", status_code=200, dependencies=[Depends(get_current_active_user)])
async def delete_messages_sessions(
    session_ids: list[str],
    session: DbSession,
    current_user: Annotated[User, Depends(get_current_active_user)],
):
    """Bulk delete messages for multiple sessions at once.

    Only deletes messages from sessions belonging to flows owned by the current user.

    Args:
        session_ids: List of session IDs to delete (max 500)
        session: Database session
        current_user: Current authenticated user

    Returns:
        Confirmation message with count of deleted sessions

    Raises:
        HTTPException: 400 if session_ids list exceeds 500 items
        HTTPException: 500 if database operation fails
    """
    # Validate input size to prevent massive SQL IN clauses
    max_sessions_per_request = 500
    if len(session_ids) > max_sessions_per_request:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot delete more than {max_sessions_per_request} sessions at once. Please batch your requests.",
        )

    if not session_ids:
        return {"message": "No sessions to delete", "deleted_count": 0}

    try:
        # First, get distinct session IDs that have messages belonging to the user's flows
        session_stmt = select(MessageTable.session_id).distinct()
        session_stmt = session_stmt.join(Flow, MessageTable.flow_id == Flow.id)
        session_stmt = session_stmt.where(Flow.user_id == current_user.id, persisted_flow_history_filter())
        session_stmt = session_stmt.where(col(MessageTable.session_id).in_(session_ids))

        result = await session.exec(session_stmt)
        from langflow.services.database.models.memory_base.model import MemoryBase, MemoryBaseSession

        tracked = await session.exec(
            select(MemoryBaseSession.session_id)
            .join(MemoryBase, MemoryBaseSession.memory_base_id == MemoryBase.id)
            .where(MemoryBase.user_id == current_user.id)
            .where(col(MemoryBaseSession.session_id).in_(session_ids))
        )
        affected_session_ids = sorted(set(result).union(tracked))
        affected_count = len(affected_session_ids)

        if not affected_session_ids:
            # No messages found for this user's flows with these session_ids
            return {"message": "No sessions to delete", "deleted_count": 0}

        async with session_storage_operation(user_id=current_user.id, session_ids=affected_session_ids):
            await _purge_memory_base_session_data(current_user.id, affected_session_ids, db=session)
            # Get message IDs to delete
            msg_stmt = select(MessageTable.id)
            msg_stmt = msg_stmt.join(Flow, MessageTable.flow_id == Flow.id)
            msg_stmt = msg_stmt.where(Flow.user_id == current_user.id, persisted_flow_history_filter())
            msg_stmt = msg_stmt.where(col(MessageTable.session_id).in_(affected_session_ids))

            msg_result = await session.exec(msg_stmt)
            message_ids = list(msg_result)

            # Delete only the messages that belong to the user
            await session.exec(
                delete(MessageTable)
                .where(col(MessageTable.id).in_(message_ids))
                .execution_options(synchronize_session="fetch")
            )
            await session.commit()
    except StorageUnavailableError as e:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(e)) from e
    except Exception as e:
        await session.rollback()
        raise HTTPException(status_code=500, detail=str(e)) from e

    return {
        "message": f"Messages deleted successfully for {affected_count} session{'s' if affected_count != 1 else ''}",
        "deleted_count": affected_count,
    }


def _compute_shared_message_flow_id(user_id: UUID, source_flow_id: UUID) -> UUID:
    """Derive the authenticated user's virtual flow ID for shared-message storage."""
    return compute_virtual_flow_id(user_id, source_flow_id, principal_type="user")


@router.get("/messages/shared/sessions")
async def get_shared_message_sessions(
    session: DbSession,
    current_user: Annotated[User, Depends(get_current_active_user)],
    source_flow_id: Annotated[UUID, Query(description="The original public flow ID")],
    limit: Annotated[int | None, Query(ge=0)] = None,
    offset: Annotated[int | None, Query(ge=0)] = None,
    include_source: Annotated[bool, Query()] = False,  # noqa: FBT002
) -> list[str] | list[dict[str, str | None]]:
    """Get session IDs for a shared/public flow, scoped to the authenticated user.

    Uses a deterministic virtual flow_id derived from the user's ID and the
    original flow ID. Only messages stored under this virtual flow_id are returned,
    most recently active session first, bounded by ``limit``/``offset``.
    """
    try:
        virtual_flow_id = _compute_shared_message_flow_id(current_user.id, source_flow_id)
        if include_source:
            stmt = select(MessageTable.session_id, _session_source_column())
        else:
            stmt = select(MessageTable.session_id)
        stmt = stmt.where(col(MessageTable.flow_id) == virtual_flow_id)

        session_ids = await session.exec(_paged_session_ids_stmt(stmt, limit=limit, offset=offset))
        if not include_source:
            return list(session_ids)
        return [{"id": row[0], "source": {2: "api", 1: "playground"}.get(row[1])} for row in session_ids]
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/messages/shared")
async def get_shared_messages(
    session: DbSession,
    current_user: Annotated[User, Depends(get_current_active_user)],
    source_flow_id: Annotated[UUID, Query(description="The original public flow ID")],
    session_id: Annotated[str | None, Query()] = None,
    order_by: Annotated[str | None, Query()] = "timestamp",
    order: Annotated[str, Query()] = "ASC",
    limit: Annotated[int | None, Query(ge=0)] = None,
    offset: Annotated[int | None, Query(ge=0)] = None,
) -> list[MessageResponse]:
    """Get messages for a shared/public flow, scoped to the authenticated user.

    Uses a deterministic virtual flow_id derived from the user's ID and the
    original flow ID. Only messages stored under this virtual flow_id are returned.
    """
    try:
        virtual_flow_id = _compute_shared_message_flow_id(current_user.id, source_flow_id)
        stmt = select(MessageTable)
        stmt = stmt.where(MessageTable.flow_id == virtual_flow_id)

        if session_id:
            from urllib.parse import unquote

            decoded_session_id = unquote(session_id)
            stmt = stmt.where(MessageTable.session_id == decoded_session_id)
        normalized_order = order.upper()
        if normalized_order not in {"ASC", "DESC"}:
            raise HTTPException(status_code=400, detail=f"Invalid order direction: {order}")
        if order_by and order_by not in ALLOWED_MESSAGE_ORDER_FIELDS:
            raise HTTPException(status_code=400, detail=f"Invalid order_by field: {order_by}")
        # Select the newest window by timestamp DESC, mirroring get_messages (issue #15023).
        effective_limit = _MESSAGES_DEFAULT_LIMIT if not limit else min(limit, _MESSAGES_MAX_LIMIT)
        stmt = stmt.order_by(col(MessageTable.timestamp).desc(), col(MessageTable.id).desc())
        if offset:
            stmt = stmt.offset(offset)
        stmt = stmt.limit(effective_limit)
        window = list(await session.exec(stmt))
        window = _sorted_for_display(window, order_by=order_by, descending=normalized_order == "DESC")
        return [_message_history_response(message) for message in window]
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.delete("/messages/shared/session/{session_id}", status_code=204)
async def delete_shared_messages_session(
    session_id: str,
    session: DbSession,
    current_user: Annotated[User, Depends(get_current_active_user)],
    source_flow_id: Annotated[UUID, Query(description="The original public flow ID")],
):
    """Delete messages for a session on a shared/public flow, scoped to the authenticated user."""
    try:
        virtual_flow_id = _compute_shared_message_flow_id(current_user.id, source_flow_id)
        stmt = (
            delete(MessageTable)
            .where(MessageTable.flow_id == virtual_flow_id)
            .where(MessageTable.session_id == session_id)
        )
        await session.exec(stmt)
    except Exception as e:
        await session.rollback()
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.put("/messages/shared/{message_id}", response_model=MessageRead)
async def update_shared_message(
    message_id: UUID,
    message: MessageUpdate,
    session: DbSession,
    current_user: Annotated[User, Depends(get_current_active_user)],
    source_flow_id: Annotated[UUID, Query(description="The original public flow ID")],
):
    """Update a message on a shared/public flow, scoped to the authenticated user."""
    try:
        virtual_flow_id = _compute_shared_message_flow_id(current_user.id, source_flow_id)
        db_message = (
            await session.exec(
                select(MessageTable).where(
                    MessageTable.id == message_id,
                    MessageTable.flow_id == virtual_flow_id,
                )
            )
        ).first()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

    if not db_message:
        raise HTTPException(status_code=404, detail="Message not found")

    _validate_message_attachment_scopes(message.files, (current_user.id, virtual_flow_id, source_flow_id))

    try:
        message_dict = message.model_dump(exclude_unset=True, exclude_none=True)
        if "text" in message_dict and message_dict["text"] != db_message.text:
            message_dict["edit"] = True
        _preserve_server_session_source(db_message, message_dict)
        db_message.sqlmodel_update(message_dict)
        session.add(db_message)
        await session.flush()
        await session.refresh(db_message)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    return _message_update_response(db_message)


@router.patch("/messages/shared/session/{old_session_id}")
async def rename_shared_session(
    old_session_id: str,
    new_session_id: Annotated[str, Query(description="The new session ID")],
    session: DbSession,
    current_user: Annotated[User, Depends(get_current_active_user)],
    source_flow_id: Annotated[UUID, Query(description="The original public flow ID")],
) -> list[MessageResponse]:
    """Rename a session on a shared/public flow, scoped to the authenticated user."""
    try:
        virtual_flow_id = _compute_shared_message_flow_id(current_user.id, source_flow_id)
        stmt = select(MessageTable).where(
            MessageTable.flow_id == virtual_flow_id,
            MessageTable.session_id == old_session_id,
        )
        messages = list(await session.exec(stmt))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

    if not messages:
        raise HTTPException(status_code=404, detail="No messages found with the given session ID")

    try:
        for message in messages:
            message.session_id = new_session_id
        session.add_all(messages)
        await session.flush()

        result = []
        for message in messages:
            await session.refresh(message)
            result.append(MessageResponse.model_validate(message, from_attributes=True))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e

    return result


@router.get("/transactions", dependencies=[Depends(get_current_active_user)])
async def get_transactions(
    flow_id: Annotated[UUID, Query()],
    session: DbSession,
    current_user: Annotated[User, Depends(get_current_active_user)],
    params: Annotated[Params | None, Depends(custom_params)],
) -> Page[TransactionLogsResponse]:
    try:
        # Flow ownership / share-grant is verified via the parent flow guard.
        # For foreign flow IDs, the endpoint returns an empty page (200)
        # to preserve response shape and avoid existence leakage.
        flow = await _ensure_flow_action_or_404(session, flow_id=flow_id, user=current_user, action=FlowAction.READ)
        if flow is None:
            from fastapi_pagination import Page as _Page

            return _Page(items=[], total=0, page=1, size=params.size if params else 50, pages=0)
        stmt = (
            select(TransactionTable)
            .join(Flow, TransactionTable.flow_id == Flow.id)
            .where(TransactionTable.flow_id == flow_id)
            .order_by(col(TransactionTable.timestamp).desc())
        )
        import warnings

        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore", category=DeprecationWarning, module=r"fastapi_pagination\.ext\.sqlalchemy"
            )
            return await apaginate(session, stmt, params=params, transformer=transform_transaction_table_for_logs)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
