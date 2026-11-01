"""Helper functions for flow CRUD and filesystem operations.

Extracted from flows.py to keep the route-handler module concise.
"""

from __future__ import annotations

import io
import os
import re
import zipfile
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from uuid import UUID

import aiofiles
from anyio import Path
from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from lfx.log import logger
from lfx.utils.file_path_security import flow_storage_scope
from pydantic import ValidationError
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from langflow.api.utils import (
    build_content_disposition,
    normalize_flow_for_export,
    remove_api_keys,
    strip_flow_secrets,
)
from langflow.api.utils.flow_history import history_http_error, history_write_summary
from langflow.api.v1.flow_conflict import require_repaired_flow_token
from langflow.services.audit import vocabulary as audit_vocab
from langflow.services.audit.operations import stage_flow_succeeded
from langflow.services.authorization.fetch import authorized_or_owner_scoped
from langflow.services.database.models.auth import AuthzShare, ShareScope
from langflow.services.database.models.base import orjson_dumps
from langflow.services.database.models.deployment.orm_guards import ensure_flow_move_allowed
from langflow.services.database.models.flow.guards import (
    LockedFlowError,
    ensure_flow_update_allowed,
    lock_flow_for_update,
    lock_flow_oplog,
)
from langflow.services.database.models.flow.model import (
    GRAPH_WRITE_OPTION_FIELDS,
    AccessTypeEnum,
    Flow,
    FlowCreate,
    FlowRead,
    FlowUpdate,
    FlowWriteRead,
    is_virtual_flow_id,
)
from langflow.services.database.models.flow.utils import get_webhook_component_in_flow
from langflow.services.database.models.folder.model import Folder
from langflow.services.database.models.folder.utils import get_default_folder_id
from langflow.services.deps import get_settings_service, get_variable_service
from langflow.services.flow_history.errors import FlowHistoryError
from langflow.services.flow_history.recorder import (
    GraphWriteResult,
    refresh_after_write,
    refuse_unreadable_graph,
    response_version_token,
    write_flow_graph,
)
from langflow.services.storage.service import StorageService
from langflow.utils.flow_secrets import HiddenFieldMetadataError, restore_redacted_flow_values

if TYPE_CHECKING:
    from collections.abc import Mapping

    from langflow.services.database.models.user.model import User


def _get_safe_flow_path(fs_path: str, user_id: UUID, storage_service: StorageService) -> Path:
    """Get a safe filesystem path for flow storage, restricted to user's flows directory.

    Allows both absolute and relative paths, but ensures they're within the user's flows directory.

    Uses ``os.path.realpath`` + ``startswith`` for containment — the sanitiser pattern
    recognised by CodeQL's ``py/path-injection`` analysis. ``realpath`` canonicalises
    the path and follows symlinks, so the returned path is safe to pass to filesystem
    operations.
    """
    if not fs_path:
        raise HTTPException(status_code=400, detail="fs_path cannot be empty")

    # Normalize path separators first (before security checks to prevent backslash bypass)
    normalized_path = fs_path.replace("\\", "/")

    # Reject directory traversal and null bytes (check normalized path)
    if ".." in normalized_path:
        raise HTTPException(
            status_code=400,
            detail="Invalid fs_path: directory traversal (..) is not allowed",
        )
    if "\x00" in normalized_path:
        raise HTTPException(
            status_code=400,
            detail="Invalid fs_path: null bytes are not allowed",
        )

    # Build and canonicalise the safe base directory path.
    base_dir = storage_service.data_dir / "flows" / str(user_id)
    try:
        base_dir_resolved = os.path.realpath(str(base_dir))
    except (OSError, ValueError) as e:
        raise HTTPException(status_code=400, detail=f"Invalid base directory: {e}") from e

    # Determine if path is absolute (Unix or Windows style)
    is_absolute = normalized_path.startswith("/") or (len(normalized_path) > 1 and normalized_path[1] == ":")

    if is_absolute:
        candidate = normalized_path
    else:
        relative_part = normalized_path.lstrip("/")
        # os.path.join is deliberate here (PTH118) to match CodeQL's sanitiser model.
        candidate = os.path.join(base_dir_resolved, relative_part) if relative_part else base_dir_resolved  # noqa: PTH118

    try:
        resolved_str = os.path.realpath(candidate)
    except (OSError, ValueError) as e:
        raise HTTPException(status_code=400, detail=f"Invalid path: {e}") from e

    # SECURITY: containment check using os.path.realpath + startswith (CodeQL-recognised).
    if resolved_str != base_dir_resolved and not resolved_str.startswith(base_dir_resolved + os.sep):
        if is_absolute:
            raise HTTPException(
                status_code=400,
                detail="Absolute path must be within your flows directory",
            )
        raise HTTPException(
            status_code=400,
            detail="Invalid path: resolves outside allowed directory",
        )

    # Return the canonicalised path — safe for subsequent filesystem operations.
    return Path(resolved_str)


# Updatable via setattr on a Flow ORM instance; anything else is dropped so callers
# cannot overwrite internal fields such as ``id``, ``user_id`` or ``version_token``.
_UPDATABLE_FLOW_FIELDS: frozenset[str] = frozenset(
    {
        "name",
        "description",
        "data",
        "is_component",
        "endpoint_name",
        "tags",
        "folder_id",
        # Omitting ``workspace_id`` would accept the payload, pass the destination
        # authorization in flows.py, then drop the write — a move the API claims succeeded.
        "workspace_id",
        "icon",
        "icon_bg_color",
        "gradient",
        "locked",
        "mcp_enabled",
        "flow_type",
        "a2a_enabled",
        "a2a_card_overrides",
        "action_name",
        "action_description",
        "access_type",
        "fs_path",
    }
)


def _apply_update_data(target: Flow, update_data: dict[str, Any]) -> None:
    """Apply *update_data* to the ORM *target*, restricted to the allowlist."""
    for key, value in update_data.items():
        if key in _UPDATABLE_FLOW_FIELDS:
            setattr(target, key, value)


async def _update_anonymous_access(session: AsyncSession, flow: Flow, update_data: Mapping[str, Any]) -> None:
    """Apply a publication decision in the same transaction as the flow update."""
    access_type = update_data.get("access_type")
    if access_type == AccessTypeEnum.PUBLIC and flow.access_type != AccessTypeEnum.PUBLIC:
        flow.anonymous_access_revoked = False
        flow.revoked_public_share_id = None
    if access_type != AccessTypeEnum.PRIVATE or flow.access_type != AccessTypeEnum.PUBLIC:
        return
    # Suppress the existing share without changing a grant managed separately
    # by authorization. An independently issued new share has a different ID.
    flow.anonymous_access_revoked = True
    flow.revoked_public_share_id = (
        await session.exec(
            select(AuthzShare.id).where(
                AuthzShare.resource_type == "flow",
                AuthzShare.resource_id == flow.id,
                AuthzShare.scope == ShareScope.PUBLIC.value,
            )
        )
    ).first()


async def _write_graph(
    session: AsyncSession,
    flow: Flow,
    update_data: dict[str, Any],
    *,
    actor_id: UUID,
    options: FlowCreate | FlowUpdate,
    expected_version_token: UUID | None,
) -> GraphWriteResult | None:
    """Move ``data`` out of *update_data* and write it through the flow's history.

    Only a graph change takes the writer's turn. A write without a graph, or one
    that leaves the graph as it is, is not checked against ``If-Match``.
    """
    if "data" not in update_data:
        return None
    if update_data["data"] != flow.data:
        await require_repaired_flow_token(session, flow, expected_version_token)
    try:
        return await write_flow_graph(
            session,
            flow,
            update_data.pop("data"),
            actor_id=actor_id,
            options=options,
            expected_version_token=expected_version_token,
        )
    except FlowHistoryError as exc:
        raise history_http_error(exc) from exc


def _refuse_unreadable_graph(flow_data: Any) -> None:
    """Answer 422, as a save does, for a new flow whose graph the flow engine cannot read."""
    try:
        refuse_unreadable_graph(flow_data)
    except FlowHistoryError as exc:
        raise history_http_error(exc) from exc


def _endpoint_name_was_explicitly_cleared(flow: FlowCreate | FlowUpdate) -> bool:
    """Return whether the request explicitly asked to clear the endpoint name."""
    return "endpoint_name" in flow.model_fields_set and flow.endpoint_name in (None, "")


def _ensure_api_flow_update_allowed(
    db_flow: Flow,
    update_data: dict[str, Any],
    *,
    persisted_values: Mapping[str, Any] | None = None,
) -> None:
    """Translate the domain lock guard into the API's 423 response."""
    try:
        ensure_flow_update_allowed(db_flow, update_data, persisted_values=persisted_values)
    except LockedFlowError as exc:
        raise HTTPException(status_code=423, detail=str(exc)) from exc


def _verify_fs_path(path: str | None, user_id: UUID, storage_service: StorageService) -> None:
    """Validate without creating files that could outlive a rejected request."""
    if path is not None:
        _get_safe_flow_path(path, user_id, storage_service)


async def _save_flow_to_fs(
    flow: Flow,
    user_id: UUID,
    storage_service: StorageService,
    *,
    pending_writes: list[tuple[Flow, UUID]] | None = None,
) -> None:
    """Save under the owner's ID, or queue the write until the upload passes validation."""
    if not flow.fs_path:
        return
    if pending_writes is not None:
        pending_writes.append((flow, user_id))
        return

    try:
        safe_path = _get_safe_flow_path(flow.fs_path, user_id, storage_service)
        await safe_path.parent.mkdir(parents=True, exist_ok=True)
        async with aiofiles.open(str(safe_path), "w") as f:
            await f.write(flow.model_dump_json())
    except HTTPException:
        raise
    except OSError as e:
        await logger.aexception("Failed to write flow %s to path %s", flow.name, flow.fs_path)
        raise HTTPException(status_code=500, detail=f"Failed to write flow to filesystem: {e}") from e


async def _deduplicate_flow_name(
    session: AsyncSession,
    name: str,
    user_id: UUID,
    *,
    fail_on_conflict: bool = False,
) -> str:
    """Return a unique flow name for *user_id*, appending ``(N)`` if needed."""
    if not (await session.exec(select(Flow).where(Flow.name == name).where(Flow.user_id == user_id))).first():
        return name

    if fail_on_conflict:
        raise HTTPException(status_code=409, detail="Name must be unique")

    flows = (
        await session.exec(
            select(Flow).where(Flow.name.like(f"{name} (%")).where(Flow.user_id == user_id)  # type: ignore[attr-defined]
        )
    ).all()

    # Extract copy-number suffixes: "MyFlow (2)" → 2
    extract_number = re.compile(rf"^{re.escape(name)} \((\d+)\)$")
    numbers = [int(m.group(1)) for f in flows if (m := extract_number.search(f.name))]

    return f"{name} ({max(numbers) + 1})" if numbers else f"{name} (1)"


async def _deduplicate_endpoint_name(
    session: AsyncSession,
    endpoint_name: str,
    user_id: UUID,
    *,
    fail_on_conflict: bool = False,
) -> str:
    """Return a unique endpoint name for *user_id*, appending ``-N`` if needed.

    Raises :class:`HTTPException` 409 when *fail_on_conflict* is ``True`` and
    the name already exists.
    """
    existing = (
        await session.exec(select(Flow).where(Flow.endpoint_name == endpoint_name).where(Flow.user_id == user_id))
    ).first()
    if not existing:
        return endpoint_name

    if fail_on_conflict:
        raise HTTPException(status_code=409, detail="Endpoint name must be unique")

    flows = (
        await session.exec(
            select(Flow)
            .where(Flow.endpoint_name.like(f"{endpoint_name}-%"))  # type: ignore[union-attr]
            .where(Flow.user_id == user_id)
        )
    ).all()

    numbers: list[int] = []
    for f in flows:
        try:
            numbers.append(int(f.endpoint_name.split("-")[-1]))
        except ValueError:
            continue

    next_num = (max(numbers) + 1) if numbers else 1
    return f"{endpoint_name}-{next_num}"


async def _validate_and_assign_folder(
    session: AsyncSession,
    db_flow: Flow,
    user_id: UUID,
    *,
    widen_for_authz: bool = False,
    authorized_existing_folder_id: UUID | None = None,
) -> None:
    """Ensure *db_flow* has a valid permission-guarded destination project.

    The OSS path falls back to the user's default project when the current
    ``folder_id`` is missing or not owned. Cross-user authorization plugins may
    preserve a foreign-owned project that the route already authorized.
    """
    old_folder_id = db_flow.folder_id
    # no_autoflush prevents the guard query (ensure_flow_move_allowed)
    # from flushing the in-progress folder_id mutation before the guard
    # has validated it.
    with session.no_autoflush:
        await _canonicalize_flow_destination(
            session,
            db_flow,
            user_id,
            reject_invalid=db_flow.folder_id is not None,
            widen_for_authz=widen_for_authz,
            authorized_existing_folder_id=authorized_existing_folder_id,
        )
        await ensure_flow_move_allowed(
            session,
            flow_id=db_flow.id,
            old_folder_id=old_folder_id,
            new_folder_id=db_flow.folder_id,
        )


async def _get_flow_destination_folder(
    session: AsyncSession,
    user_id: UUID,
    folder_id: UUID,
    *,
    widen_for_authz: bool = False,
    authorized_existing_folder_id: UUID | None = None,
) -> Folder | None:
    """Load a non-system project using authorization-aware owner scoping."""
    if folder_id == authorized_existing_folder_id:
        # The exact current folder came from an already-authorized flow row.
        # Preserve it for in-place edits without widening a requested move.
        folder = (await session.exec(select(Folder).where(Folder.id == folder_id))).first()
    elif widen_for_authz:
        folder = await authorized_or_owner_scoped(
            session,
            Folder,
            id_column=col(Folder.id),
            resource_id=folder_id,
            owner_column=col(Folder.user_id),
            owner_id=user_id,
        )
    else:
        folder = (await session.exec(select(Folder).where(Folder.id == folder_id, Folder.user_id == user_id))).first()
    # Ownerless folders are system-managed and are never valid write targets.
    return folder if folder is not None and folder.user_id is not None else None


async def _resolve_flow_destination(
    session: AsyncSession,
    user_id: UUID,
    requested_folder_id: UUID | None,
    *,
    fallback_folder_id: UUID | None = None,
    reject_invalid: bool = False,
    widen_for_authz: bool = False,
    authorized_existing_folder_id: UUID | None = None,
) -> tuple[UUID | None, UUID]:
    """Resolve the folder/workspace tuple that a flow write will actually use.

    Folder membership is canonical. When ``widen_for_authz`` is set, an enabled
    authorization plugin that supports cross-user fetch may resolve a project
    owned by another user so the caller's permission check can decide access.
    The default path remains owner-scoped. A missing or stale caller folder keeps
    the established API behavior of falling back to the user's default folder,
    but callers must authorize this resolved tuple before writing.
    """
    folder_id = requested_folder_id if requested_folder_id is not None else fallback_folder_id
    folder = None
    if folder_id is not None:
        folder = await _get_flow_destination_folder(
            session,
            user_id,
            folder_id,
            widen_for_authz=widen_for_authz,
            authorized_existing_folder_id=authorized_existing_folder_id,
        )
        if folder is None and requested_folder_id is not None and reject_invalid:
            raise HTTPException(status_code=400, detail="Folder not found")
    if folder is None:
        default_folder_id = await get_default_folder_id(session, user_id)
        folder = (
            await session.exec(select(Folder).where(Folder.id == default_folder_id, Folder.user_id == user_id))
        ).first()
    if folder is None:
        raise HTTPException(status_code=400, detail="Folder not found")
    return folder.workspace_id, folder.id


async def destination_folder_owner_id(session: AsyncSession, folder_id: UUID | None) -> UUID | None:
    """Return who owns the project a flow is about to be created in.

    A flow being created has no owner yet, so the destination project is the
    only ownership the CREATE check can consult. Read it from the stored row
    after canonicalization — a caller-supplied folder_id may have been
    redirected to the caller's default project, and the payload can never be
    trusted to assert who owns a project.
    """
    if folder_id is None:
        return None
    folder = await session.get(Folder, folder_id)
    return getattr(folder, "user_id", None)


async def _resolve_new_flow_owner(
    session: AsyncSession,
    creator_id: UUID,
    folder_id: UUID | None,
    *,
    widen_for_authz: bool,
) -> UUID:
    """Return who owns a flow that is about to be created in *folder_id*.

    A project is the ownership boundary for the flows it contains. Every
    owner-scoped query keys on ``Flow.user_id``: ``read_project`` filters a
    project's flow list by it, and ``delete_project`` / ``_apply_project_update``
    sweep only the project owner's rows. A flow whose owner differs from its
    project's owner therefore falls out of both sides' project views — the owner
    cannot enumerate what is in their own project, and the creator has no project
    of their own that contains it.

    Only the authorized cross-user CREATE path sets ``widen_for_authz``; every
    other destination (moves, upserts, bulk creates) resolves owner-scoped and
    cannot land a flow in a foreign project. So this is the one place ownership
    has to follow the destination rather than the caller.
    """
    if not widen_for_authz or folder_id is None:
        return creator_id
    folder_owner_id = await destination_folder_owner_id(session, folder_id)
    # A missing or ownerless (system-managed) folder is not a valid write target:
    # ``_validate_and_assign_folder`` redirects it to the creator's default
    # project, so the creator stays the owner.
    return folder_owner_id if folder_owner_id is not None else creator_id


async def _canonicalize_flow_destination(
    session: AsyncSession,
    flow: Flow | FlowCreate | FlowUpdate,
    user_id: UUID,
    *,
    fallback_folder_id: UUID | None = None,
    reject_invalid: bool = False,
    widen_for_authz: bool = False,
    authorized_existing_folder_id: UUID | None = None,
) -> tuple[UUID | None, UUID]:
    """Apply the canonical destination tuple to a flow payload or row."""
    workspace_id, folder_id = await _resolve_flow_destination(
        session,
        user_id,
        flow.folder_id,
        fallback_folder_id=fallback_folder_id,
        reject_invalid=reject_invalid,
        widen_for_authz=widen_for_authz,
        authorized_existing_folder_id=authorized_existing_folder_id,
    )
    flow.folder_id = folder_id
    flow.workspace_id = workspace_id
    return workspace_id, folder_id


async def _validate_new_flow_id(session: AsyncSession, flow_id: UUID | None) -> None:
    """Keep new flow IDs out of public history and legacy user storage namespaces."""
    if flow_id is None:
        return
    if is_virtual_flow_id(flow_id):
        raise HTTPException(status_code=400, detail="UUID5 flow IDs are reserved for public execution histories.")
    from langflow.services.database.models.user.model import User

    if await session.get(User, flow_id) is not None:
        raise HTTPException(status_code=400, detail="Flow IDs must not collide with a user ID.")


async def _ensure_unused_flow_storage(storage_service: StorageService, flow_id: UUID | None) -> None:
    """Reserve caller-selected IDs only when both file namespaces are empty."""
    if flow_id is None:
        return
    try:
        occupied = await storage_service.namespace_in_use(flow_storage_scope(flow_id))
        if not occupied:
            occupied = await storage_service.namespace_in_use(str(flow_id))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Could not verify flow storage availability.") from exc
    if occupied:
        raise HTTPException(status_code=409, detail="Flow ID unavailable. Choose a different ID.")


async def _new_flow(
    *,
    session: AsyncSession,
    flow: FlowCreate,
    user_id: UUID,
    storage_service: StorageService,
    flow_id: UUID | None = None,
    fail_on_endpoint_conflict: bool = False,
    fail_on_name_conflict: bool = False,
    validate_folder: bool = False,
    widen_for_authz: bool = False,
    propagate_unhandled_errors: bool = False,
    save_to_fs: bool = True,
    pending_writes: list[tuple[Flow, UUID]] | None = None,
    reconcile_triggers: bool = True,
    update_webhook: bool = False,
):
    """Create or upsert a flow.

    Args:
        session: Database session.
        flow: Flow creation data.
        user_id: Caller creating the flow. The flow's owner follows its destination
            project, so this is the owner unless an authorized cross-user create
            targets a project owned by someone else.
        storage_service: Service for filesystem operations.
        flow_id: Allows PUT upsert to create flows with a specific ID for syncing between instances.
        fail_on_endpoint_conflict: PUT should fail predictably on conflicts rather than silently renaming.
        fail_on_name_conflict: Fail when a flow name already belongs to the destination owner.
        validate_folder: Validates folder_id under the active authorization fetch mode for external upserts.
        widen_for_authz: Preserve a cross-user destination that the route already authorized.
        propagate_unhandled_errors: Let the caller own retry and sanitization of unexpected failures.
        save_to_fs: Write flow JSON to the owner-scoped filesystem after saving.
        pending_writes: Collect owner-scoped file writes for a multi-flow upload.
        reconcile_triggers: Reconcile trigger rows after saving the flow.
        update_webhook: Recompute the webhook flag from the saved flow data.
    """
    try:
        effective_id = flow_id if flow_id is not None else flow.id
        await _validate_new_flow_id(session, effective_id)
        _refuse_unreadable_graph(flow.data)
        # Ownership follows the destination project, so it has to be resolved
        # before anything keyed on the owner: the filesystem sandbox, the
        # ``(user_id, name)`` / ``(user_id, endpoint_name)`` de-duplication, and
        # the folder validation below all scope to the flow's owner, not to
        # whoever issued the request.
        owner_id = await _resolve_new_flow_owner(
            session,
            user_id,
            flow.folder_id,
            widen_for_authz=widen_for_authz,
        )

        _verify_fs_path(flow.fs_path, owner_id, storage_service)

        if validate_folder and flow.folder_id is not None:
            folder = await _get_flow_destination_folder(
                session,
                owner_id,
                flow.folder_id,
                widen_for_authz=widen_for_authz,
            )
            if not folder:
                raise HTTPException(status_code=400, detail="Folder not found")

        # Set user_id (ignore any user_id from body for security)
        flow.user_id = owner_id
        flow.name = await _deduplicate_flow_name(
            session,
            flow.name,
            owner_id,
            fail_on_conflict=fail_on_name_conflict,
        )

        if flow.endpoint_name:
            flow.endpoint_name = await _deduplicate_endpoint_name(
                session, flow.endpoint_name, owner_id, fail_on_conflict=fail_on_endpoint_conflict
            )

        # Exclude the id field from FlowCreate so that Flow.id (UUID, non-optional)
        # always gets its default_factory uuid4 unless we explicitly override it below.
        db_flow = Flow.model_validate(flow.model_dump(exclude={"id"}))

        # Apply the stable ID: explicit flow_id param (PUT upsert) takes precedence,
        # then flow.id (stable import from FlowCreate), then the uuid4 default.
        if effective_id is not None:
            db_flow.id = effective_id

        db_flow.updated_at = datetime.now(timezone.utc)
        db_flow.last_modified_by = user_id
        await _validate_and_assign_folder(session, db_flow, owner_id, widen_for_authz=widen_for_authz)

        session.add(db_flow)
        await session.flush()
        # Check while the new row holds the ID, before publishing it to readers.
        await _ensure_unused_flow_storage(storage_service, effective_id)
        await session.refresh(db_flow)
        await stage_flow_succeeded(
            session,
            action=audit_vocab.FLOW_CREATE,
            operation=audit_vocab.AuditOperation.CREATE,
            flow_id=db_flow.id,
            flow_name=db_flow.name,
            written_fields=flow.model_fields_set - GRAPH_WRITE_OPTION_FIELDS,
            project_after=db_flow.folder_id,
        )
        if update_webhook:
            db_flow.webhook = get_webhook_component_in_flow(db_flow.data or {}) is not None
            session.add(db_flow)
            await session.flush()
        if reconcile_triggers:
            await _reconcile_flow_triggers(
                session,
                flow_id=db_flow.id,
                owner_id=db_flow.user_id,
                flow_data=db_flow.data,
            )
        if save_to_fs:
            await _save_flow_to_fs(db_flow, owner_id, storage_service, pending_writes=pending_writes)

        return FlowRead.model_validate(db_flow, from_attributes=True)
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        if propagate_unhandled_errors:
            raise
        await logger.aerror("Error creating flow", error_type=type(exc).__name__)
        raise HTTPException(status_code=500, detail="An internal error occurred while creating the flow.") from exc


async def _reconcile_flow_triggers(
    session: AsyncSession,
    *,
    flow_id: UUID,
    owner_id: UUID | None,
    flow_data: dict | None,
) -> None:
    """Sync the flow's trigger rows to its trigger nodes, on every save path.

    Kept as a thin wrapper so all three save paths (create, PUT update, PATCH)
    call the same thing — the asymmetry the ``webhook`` flag recompute has, where
    ``_new_flow`` skips it, is exactly the bug this avoids. Reconciliation never
    raises: a flow save is the user's document, not trigger bookkeeping.
    """
    from langflow.services.triggers.reconciliation import reconcile_flow_triggers_safely

    await reconcile_flow_triggers_safely(session, flow_id=flow_id, owner_id=owner_id, flow_data=flow_data)


async def _read_flow(
    session: AsyncSession,
    flow_id: UUID,
    user_id: UUID,
    *,
    for_update: bool = False,
):
    """Read a flow.

    When the registered authorization service supports cross-user fetch
    (authorization plugin), the row is loaded by id alone and the caller's
    ``ensure_flow_permission`` decides access. Otherwise the query stays
    owner-scoped so the OSS pass-through default cannot widen visibility.
    """
    from langflow.services.authorization.fetch import authorized_or_owner_scoped

    if for_update:
        # The flow's write lock before its row lock, in the order multiplayer writers take them.
        await lock_flow_oplog(session, flow_id)
    return await authorized_or_owner_scoped(
        session,
        Flow,
        id_column=col(Flow.id),
        resource_id=flow_id,
        owner_column=col(Flow.user_id),
        owner_id=user_id,
        for_update=for_update,
    )


async def _update_existing_flow(
    *,
    session: AsyncSession,
    existing_flow: Flow,
    flow: FlowCreate,
    current_user: User,
    storage_service: StorageService,
    save_to_fs: bool = True,
    pending_writes: list[tuple[Flow, UUID]] | None = None,
    reconcile_triggers: bool = True,
    preserve_explicit_nulls: bool = False,
    locked_flow_persisted_values: Mapping[str, Any] | None = None,
    expected_version_token: UUID | None = None,
) -> FlowWriteRead:
    """Update an existing flow (PUT update path).

    Similar to update_flow but:
    - Fails on name/endpoint_name conflict with OTHER flows (409)
    - Keeps existing folder_id if not provided in request

    ``current_user`` is the *actor* (the API caller). The flow's owner is
    ``existing_flow.user_id``. When the actor is not the owner — a cross-user
    shared edit allowed by a registered authorization plugin — ownership-
    bound state (folder, fs_path, ownership) must stay rooted at the owner,
    otherwise the write silently retargets folders/storage that belong to the
    actor. This mirrors the cross-user semantics already enforced by
    ``_patch_flow``.

    ``locked_flow_persisted_values`` overrides ``existing_flow``'s in-memory
    fields for the locked-flow diff only (see ``ensure_flow_update_allowed``).
    Atomic project replacement passes the flow's pre-rename name/endpoint_name
    here: it temporarily renames the row before calling this function, and
    without the override a locked flow's own (unchanged) name would look
    changed against that interim value.
    """
    await lock_flow_for_update(session, existing_flow)

    settings_service = get_settings_service()
    actor_user_id = current_user.id
    owner_user_id: UUID = existing_flow.user_id
    is_owner_edit = owner_user_id == actor_user_id
    existing_folder_id = existing_flow.folder_id

    # Non-owner edits cannot relocate the flow into folders or storage they
    # own, nor transfer ownership. Reject early so the failure is explicit
    # rather than corrupting scope downstream.
    if not is_owner_edit:
        if flow.folder_id is not None and flow.folder_id != existing_flow.folder_id:
            raise HTTPException(
                status_code=403,
                detail="Cannot change folder of a flow you do not own.",
            )
        if flow.fs_path is not None and flow.fs_path != existing_flow.fs_path:
            raise HTTPException(
                status_code=403,
                detail="Cannot change fs_path of a flow you do not own.",
            )
        if flow.user_id is not None and flow.user_id != owner_user_id:
            raise HTTPException(
                status_code=403,
                detail="Cannot transfer ownership of a flow you do not own.",
            )
        # ``a2a_enabled`` defaults to False (not None) on FlowCreate, so gate on
        # model_fields_set to block only an explicit, differing change.
        if "a2a_enabled" in flow.model_fields_set and flow.a2a_enabled != existing_flow.a2a_enabled:
            raise HTTPException(
                status_code=403,
                detail="Cannot change a2a_enabled of a flow you do not own.",
            )
        if (
            "a2a_card_overrides" in flow.model_fields_set
            and flow.a2a_card_overrides != existing_flow.a2a_card_overrides
        ):
            raise HTTPException(
                status_code=403,
                detail="Cannot change a2a_card_overrides of a flow you do not own.",
            )

    # Validate fs_path if provided (use `is not None` to catch empty strings).
    # Path safety is scoped to the *owner* — fs_path lives under the owner's
    # storage namespace, so we must not authorize it against the actor's.
    if flow.fs_path is not None:
        _verify_fs_path(flow.fs_path, owner_user_id, storage_service)

    # Validate folder_id if provided — scoped to the owner so a non-owner
    # cannot land the flow in their own default folder via this code path.
    if flow.folder_id is not None:
        folder = await _get_flow_destination_folder(
            session,
            owner_user_id,
            flow.folder_id,
            authorized_existing_folder_id=existing_folder_id,
        )
        if not folder:
            raise HTTPException(status_code=400, detail="Folder not found")

    # Check name uniqueness against the *owner's* flows (the unique constraint
    # is (user_id, name); checking against the actor's namespace would miss
    # collisions when actor != owner).
    if flow.name and flow.name != existing_flow.name:
        name_conflict = (
            await session.exec(
                select(Flow).where(
                    Flow.name == flow.name,
                    Flow.user_id == owner_user_id,
                    Flow.id != existing_flow.id,
                )
            )
        ).first()
        if name_conflict:
            raise HTTPException(status_code=409, detail="Name must be unique")

    # Check endpoint_name uniqueness — same owner-scope rationale.
    if flow.endpoint_name and flow.endpoint_name != existing_flow.endpoint_name:
        endpoint_conflict = (
            await session.exec(
                select(Flow).where(
                    Flow.endpoint_name == flow.endpoint_name,
                    Flow.user_id == owner_user_id,
                    Flow.id != existing_flow.id,
                )
            )
        ).first()
        if endpoint_conflict:
            raise HTTPException(status_code=409, detail="Endpoint name must be unique")

    # Ordinary PUT retains its legacy null-as-omitted behavior. Atomic
    # replacement must apply explicit nulls so a rollback can clear old values.
    update_data = flow.model_dump(
        exclude_unset=True, exclude_none=not preserve_explicit_nulls, exclude=GRAPH_WRITE_OPTION_FIELDS
    )
    if not is_owner_edit and isinstance(update_data.get("data"), dict):
        try:
            update_data["data"] = restore_redacted_flow_values(update_data["data"], existing_flow.data)
        except HiddenFieldMetadataError as exc:
            raise HTTPException(
                status_code=400, detail="Cannot change hidden fields or executable graph data in a shared flow."
            ) from exc

    # Preserve the existing endpoint unless the request explicitly clears it.
    if _endpoint_name_was_explicitly_cleared(flow):
        update_data["endpoint_name"] = None

    # Remove id and user_id from update data (security)
    update_data.pop("id", None)
    update_data.pop("user_id", None)

    # If folder_id not provided, keep existing
    if "folder_id" not in update_data or update_data.get("folder_id") is None:
        update_data.pop("folder_id", None)
    elif update_data["folder_id"] != existing_flow.folder_id:
        await ensure_flow_move_allowed(
            session,
            flow_id=existing_flow.id,
            old_folder_id=existing_flow.folder_id,
            new_folder_id=update_data["folder_id"],
        )

    _ensure_api_flow_update_allowed(existing_flow, update_data, persisted_values=locked_flow_persisted_values)

    if settings_service.settings.remove_api_keys:
        update_data = remove_api_keys(update_data)

    await _update_anonymous_access(session, existing_flow, update_data)

    # Taken before the graph moves into its history write, which removes ``data``.
    written_fields = update_data.keys() & _UPDATABLE_FLOW_FIELDS
    graph_write = await _write_graph(
        session,
        existing_flow,
        update_data,
        actor_id=actor_user_id,
        options=flow,
        expected_version_token=expected_version_token,
    )
    _apply_update_data(existing_flow, update_data)

    await _validate_and_assign_folder(
        session,
        existing_flow,
        owner_user_id,
        authorized_existing_folder_id=existing_folder_id,
    )

    webhook_component = get_webhook_component_in_flow(existing_flow.data or {})
    existing_flow.webhook = webhook_component is not None
    existing_flow.updated_at = datetime.now(timezone.utc)

    session.add(existing_flow)
    await session.flush()
    await refresh_after_write(session, existing_flow, graph_write)
    await stage_flow_succeeded(
        session,
        action=audit_vocab.FLOW_WRITE,
        operation=audit_vocab.AuditOperation.REPLACE,
        flow_id=existing_flow.id,
        flow_name=existing_flow.name,
        written_fields=written_fields,
        project_before=existing_folder_id,
        project_after=existing_flow.folder_id,
    )
    if reconcile_triggers and "data" in update_data:
        await _reconcile_flow_triggers(
            session, flow_id=existing_flow.id, owner_id=existing_flow.user_id, flow_data=existing_flow.data
        )
    if save_to_fs:
        # Writes happen under the owner's storage namespace, not the actor's.
        await _save_flow_to_fs(existing_flow, owner_user_id, storage_service, pending_writes=pending_writes)

    return FlowWriteRead.model_validate(existing_flow, from_attributes=True).model_copy(
        update={
            "history": history_write_summary(graph_write),
            "version_token": await response_version_token(session, existing_flow),
        }
    )


async def _patch_flow(
    *,
    session: AsyncSession,
    db_flow: Flow,
    flow: FlowUpdate,
    user_id: UUID,
    storage_service: StorageService,
    expected_version_token: UUID | None = None,
) -> FlowWriteRead:
    """Apply a partial update (PATCH) to an existing flow and return what it wrote.

    ``user_id`` is the *actor* — the caller making the patch. The flow's
    owner is ``db_flow.user_id``. For shared edits (actor != owner) we keep
    folder/fs operations rooted at the owner so a non-owner write does not
    silently move the flow into the actor's folder or write into the actor's
    fs namespace; the actor cannot change ownership-bound state at all.
    """
    await lock_flow_for_update(session, db_flow)

    settings_service = get_settings_service()

    owner_user_id: UUID = db_flow.user_id
    is_owner_edit = owner_user_id == user_id
    existing_folder_id = db_flow.folder_id

    # PATCH follows the same rule: None-valued fields are omitted unless
    # explicitly reintroduced below (for example endpoint_name clear).
    update_data = flow.model_dump(exclude_unset=True, exclude_none=True, exclude=GRAPH_WRITE_OPTION_FIELDS)
    if not is_owner_edit and isinstance(update_data.get("data"), dict):
        try:
            update_data["data"] = restore_redacted_flow_values(update_data["data"], db_flow.data)
        except HiddenFieldMetadataError as exc:
            raise HTTPException(
                status_code=400, detail="Cannot change hidden fields or executable graph data in a shared flow."
            ) from exc

    # Preserve the existing endpoint unless the request explicitly clears it.
    if _endpoint_name_was_explicitly_cleared(flow):
        update_data["endpoint_name"] = None

    _ensure_api_flow_update_allowed(db_flow, update_data)

    # A non-owner editing a shared flow must not be able to relocate the
    # flow into folders or storage they own. Reject ownership-bound mutations
    # explicitly so the failure surfaces in the response instead of silently
    # corrupting scope inside ``_validate_and_assign_folder``.
    if not is_owner_edit:
        if "folder_id" in update_data and update_data["folder_id"] != db_flow.folder_id:
            raise HTTPException(
                status_code=403,
                detail="Cannot change folder of a flow you do not own.",
            )
        if "fs_path" in update_data and update_data["fs_path"] != db_flow.fs_path:
            raise HTTPException(
                status_code=403,
                detail="Cannot change fs_path of a flow you do not own.",
            )
        if "workspace_id" in update_data and update_data["workspace_id"] != db_flow.workspace_id:
            raise HTTPException(
                status_code=403,
                detail="Cannot change workspace of a flow you do not own.",
            )
        if "user_id" in update_data and update_data["user_id"] != owner_user_id:
            raise HTTPException(
                status_code=403,
                detail="Cannot transfer ownership of a flow you do not own.",
            )
        if "a2a_enabled" in update_data and update_data["a2a_enabled"] != db_flow.a2a_enabled:
            raise HTTPException(
                status_code=403,
                detail="Cannot change a2a_enabled of a flow you do not own.",
            )
        if "a2a_card_overrides" in update_data and update_data["a2a_card_overrides"] != db_flow.a2a_card_overrides:
            raise HTTPException(
                status_code=403,
                detail="Cannot change a2a_card_overrides of a flow you do not own.",
            )

    if "folder_id" in update_data and update_data["folder_id"] != db_flow.folder_id:
        await ensure_flow_move_allowed(
            session,
            flow_id=db_flow.id,
            old_folder_id=db_flow.folder_id,
            new_folder_id=update_data["folder_id"],
        )

    if settings_service.settings.remove_api_keys:
        update_data = remove_api_keys(update_data)

    await _update_anonymous_access(session, db_flow, update_data)

    # Taken before the graph moves into its history write, which removes ``data``.
    written_fields = update_data.keys() & _UPDATABLE_FLOW_FIELDS
    graph_write = await _write_graph(
        session,
        db_flow,
        update_data,
        actor_id=user_id,
        options=flow,
        expected_version_token=expected_version_token,
    )
    _apply_update_data(db_flow, update_data)

    # Validate fs_path if it was changed (will raise HTTPException if invalid).
    # fs_path lives under the owner's storage namespace, so the owner id
    # gates the safe-path check.
    if "fs_path" in update_data:
        _verify_fs_path(db_flow.fs_path, owner_user_id, storage_service)

    webhook_component = get_webhook_component_in_flow(db_flow.data) if db_flow.data else None
    db_flow.webhook = webhook_component is not None
    db_flow.updated_at = datetime.now(timezone.utc)

    # Folder validation must be scoped to the owner — otherwise a non-owner
    # edit would land in the actor's default folder (see ``_validate_and_assign_folder``).
    await _validate_and_assign_folder(
        session,
        db_flow,
        owner_user_id,
        authorized_existing_folder_id=existing_folder_id,
    )

    session.add(db_flow)
    await session.flush()
    await refresh_after_write(session, db_flow, graph_write)
    await stage_flow_succeeded(
        session,
        action=audit_vocab.FLOW_WRITE,
        operation=audit_vocab.AuditOperation.PATCH,
        flow_id=db_flow.id,
        flow_name=db_flow.name,
        written_fields=written_fields,
        project_before=existing_folder_id,
        project_after=db_flow.folder_id,
    )
    if "data" in update_data:
        await _reconcile_flow_triggers(session, flow_id=db_flow.id, owner_id=db_flow.user_id, flow_data=db_flow.data)
    # Writes happen under the owner's storage namespace, not the actor's.
    await _save_flow_to_fs(db_flow, owner_user_id, storage_service)

    return FlowWriteRead.model_validate(db_flow, from_attributes=True).model_copy(
        update={
            "history": history_write_summary(graph_write),
            "version_token": await response_version_token(session, db_flow),
        }
    )


def _sanitize_flow_filename(raw_name: str, fallback_id: str = "flow") -> str:
    """Return a filesystem-safe filename from a flow name.

    Strips directory separators, null bytes, and Windows reserved device names.
    """
    name = str(raw_name).replace("/", "_").replace("\\", "_")
    name = name.replace("\x00", "").replace("..", "_").strip()
    # Reject Windows reserved device names (CON, PRN, AUX, NUL, COM1-9, LPT1-9)
    import re as _re

    if _re.match(r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\..+)?$", name, _re.IGNORECASE):
        name = f"_{name}"
    return name or fallback_id


async def _export_variable_names(session: AsyncSession, owner_id: UUID | None) -> frozenset[str]:
    """Return the global-variable names a flow owner's export may keep as bindings.

    Export keeps a ``load_from_db`` value only when it names one of the owner's
    existing global variables, so a literal secret behind a stale flag is not
    exported even when it is shaped like a variable name.
    """
    if owner_id is None:
        return frozenset()
    names = await get_variable_service().list_variables(user_id=owner_id, session=session)
    return frozenset(name for name in names if name)


async def _build_flows_download_response(
    session: AsyncSession,
    flows: list[Flow],
    *,
    caller_id: UUID,
) -> StreamingResponse | dict:
    """Build a download response (ZIP or single JSON) for the given flows.

    Strips secret field values and normalises for git-friendly export before
    packaging. Scrubbing uses the metadata-driven scrubber rather than the
    legacy API-key-name matcher, so ``password``-marked fields under ordinary
    names and credential-bearing connection strings are cleared too. Global
    variable bindings survive only when they name one of the flow owner's
    variables.
    """
    # A shared reader's in-app view hides even variable names. The download
    # must follow that same rule; only an owner may export their bindings.
    owner_variable_names = await _export_variable_names(session, caller_id)
    normalised_flows = [
        normalize_flow_for_export(
            strip_flow_secrets(
                flow.model_dump(),
                known_variable_names=owner_variable_names if flow.user_id == caller_id else frozenset(),
            )
        )
        for flow in flows
    ]

    if len(normalised_flows) > 1:
        zip_stream = io.BytesIO()
        with zipfile.ZipFile(zip_stream, "w") as zip_file:
            for flow_dict in normalised_flows:
                flow_json = orjson_dumps(flow_dict, sort_keys=True)
                raw_name = str(flow_dict.get("name", "flow"))
                safe_name = _sanitize_flow_filename(raw_name, str(flow_dict.get("id", "flow")))
                zip_file.writestr(f"{safe_name}.json", flow_json)

        zip_stream.seek(0)
        current_time = datetime.now(tz=timezone.utc).astimezone().strftime("%Y%m%d_%H%M%S")
        filename = f"{current_time}_langflow_flows.zip"

        cd = build_content_disposition(filename)
        return StreamingResponse(
            zip_stream,
            media_type="application/x-zip-compressed",
            headers={"Content-Disposition": cd},
        )
    return normalised_flows[0]
