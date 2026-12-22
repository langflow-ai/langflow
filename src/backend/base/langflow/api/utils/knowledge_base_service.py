"""CRUD + backfill helpers for ``knowledge_base`` rows.

Two responsibilities:

1. **Dual-write** helpers the existing KB code paths can adopt without
   a big-bang refactor — every ``create_record`` / ``update_stats``
   call is paired with continued JSON-file writes in ``kb_helpers`` so
   older service versions still see an intact filesystem view.

2. **DB-first read** helper that consolidates metadata from either the
   row or the on-disk JSON, whichever is populated. New KBs live only
   in the DB after Phase 1.5; older KBs continue to work because the
   startup reconciliation upserts rows for any directory that lacks one.

Kept small and procedural on purpose — no repository class because
the CRUD surface is tiny (create, upsert, update counters, update
status, delete, get_by_*_, list_by_user, backfill_from_disk) and
Phase 2's new endpoints will add their own query methods alongside.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from lfx.log.logger import logger
from lfx.services.authorization.base import ResourceVisibilityScope
from sqlmodel import select

from langflow.services.database.models.knowledge_base import KnowledgeBaseRecord, KnowledgeBaseStatus
from langflow.services.deletion_hooks import (
    RESOURCE_KNOWLEDGE_BASE,
    VIA_CASCADE,
    VIA_REQUEST,
    DeletionContext,
    run_post_deletion_hooks,
    run_pre_deletion_hooks,
)
from langflow.services.deps import session_scope
from langflow.services.memory_base.embedding_helpers import infer_embedding_provider

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlmodel.ext.asyncio.session import AsyncSession

    from langflow.services.jobs.service import JobService


class _UnsetType:
    """Sentinel for optional fields where ``None`` is a valid value."""


_UNSET = _UnsetType()


def get_embedding_provider(model_selection: Any) -> str:
    """Extract the provider name from a ``model_selection`` payload.

    ``model_selection`` is the canonical source of truth for embedding
    config on a KB; this helper centralizes the "what provider is this
    KB on" lookup so the answer doesn't drift between callers.

    Accepts the persisted dict shape (``{"name": ..., "provider": ...}``),
    the list-wrapped shape used by some unified-models entry points, or
    ``None``. Returns ``"Unknown"`` when nothing usable is present so
    list-style API responses can render a stable column.
    """
    selection = _coerce_model_dict(model_selection)
    if not selection:
        return "Unknown"
    provider = selection.get("provider")
    return str(provider).strip() if provider else "Unknown"


def get_embedding_model(model_selection: Any) -> str:
    """Extract the model name from a ``model_selection`` payload.

    Counterpart to :func:`get_embedding_provider`. Returns ``""`` (rather
    than ``"Unknown"``) on missing input — call sites distinguish
    "model unknown" (display-only) from "model missing" (don't try to
    instantiate embeddings).
    """
    selection = _coerce_model_dict(model_selection)
    if not selection:
        return ""
    name = selection.get("name")
    return str(name).strip() if name else ""


def _coerce_model_dict(model_selection: Any) -> dict[str, Any] | None:
    """Coerce ``model_selection`` to the canonical single-dict form."""
    if model_selection is None:
        return None
    if isinstance(model_selection, list):
        return model_selection[0] if model_selection else None
    if isinstance(model_selection, dict):
        return model_selection
    return None


async def create_record(
    *,
    user_id: UUID,
    name: str,
    model_selection: dict[str, Any] | list[dict[str, Any]] | None = None,
    chunk_size: int = 1000,
    chunk_overlap: int = 200,
    separator: str | None = None,
    column_config: list[dict[str, Any]] | None = None,
    backend_type: str = "sqlite",
    backend_config: dict[str, Any] | None = None,
    chunks: int = 0,
    words: int = 0,
    characters: int = 0,
    size_bytes: int = 0,
    source_types: list[str] | None = None,
    record_id: UUID | None = None,
) -> KnowledgeBaseRecord:
    """Insert a new KB record. Caller should already hold the name lock.

    ``model_selection`` is the single source of truth for embedding
    config — the legacy ``embedding_provider`` / ``embedding_model``
    flat columns were dropped in favor of the
    :func:`get_embedding_provider` / :func:`get_embedding_model` helpers
    that read from ``model_selection``. Callers that previously passed
    those two params now just supply ``model_selection``.
    """
    from langflow.api.utils.kb_helpers import validate_kb_name
    from langflow.services.knowledge_base_storage.coordinator import ensure_legacy_name_available

    validate_kb_name(name)
    if backend_type != "chroma":
        # All creates, including Knowledge components and Memory stores, must
        # preserve names owned by sources the startup scan has not adopted yet.
        await ensure_legacy_name_available(user_id, name)
    normalized_selection = _normalize_model_selection(model_selection)
    record = KnowledgeBaseRecord(
        id=record_id or uuid4(),
        name=name,
        user_id=user_id,
        model_selection=normalized_selection,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        separator=separator,
        column_config=column_config or [],
        backend_type=backend_type,
        backend_config=backend_config or {},
        chunks=chunks,
        words=words,
        characters=characters,
        size_bytes=size_bytes,
        source_types=sorted(set(source_types or [])),
        status=KnowledgeBaseStatus.READY.value,
    )
    async with session_scope() as session:
        session.add(record)
        await session.commit()
        await session.refresh(record)
    if backend_type == "sqlite":
        from langflow.services.knowledge_base_storage.runtime import backend_for_record

        backend = None
        try:
            backend = await backend_for_record(record, create=True)
            await backend.ensure_ready()
        except BaseException:
            # A failed initialization must not leave a ready, apparently empty
            # KB. The UUID directory is never adopted by another create.
            async with session_scope() as session:
                failed_record = await session.get(KnowledgeBaseRecord, record.id)
                if failed_record is not None:
                    await session.delete(failed_record)
                    await session.commit()
            raise
        finally:
            if backend is not None:
                await backend.teardown()
    return record


async def get_by_user_and_name(user_id: UUID, name: str) -> KnowledgeBaseRecord | None:
    """Find a knowledge base within the specified owner namespace."""
    async with session_scope() as session:
        stmt = select(KnowledgeBaseRecord).where(
            KnowledgeBaseRecord.user_id == user_id,
            KnowledgeBaseRecord.name == name,
        )
        result = await session.exec(stmt)
        return result.first()


async def get_by_id(record_id: UUID) -> KnowledgeBaseRecord | None:
    """Read a knowledge base by UUID, leaving authorization to the caller."""
    async with session_scope() as session:
        return await session.get(KnowledgeBaseRecord, record_id)


async def list_by_name(name: str) -> list[KnowledgeBaseRecord]:
    """Return every KB record with the given ``name`` across all users.

    Cross-user share resolution: ``(user_id, name)`` is the unique key per
    user, but the name itself can collide across users. Callers that need
    to find a non-owned KB referenced by a share grant scan name matches and
    let the enforcer pick the one the actor can reach.
    """
    async with session_scope() as session:
        stmt = select(KnowledgeBaseRecord).where(KnowledgeBaseRecord.name == name)
        result = await session.exec(stmt)
        return list(result.all())


_shared_kb_for_run_enabled: Callable[[], bool] | None = None


def register_shared_kb_for_run(enabled: Callable[[], bool]) -> None:
    """Let a flow run use a KB it does not own, when authorization shares it to the running identity.

    OSS never registers this, so a run sees only the KBs of the user it runs as. A downstream plane registers it for
    the runs where the running identity is not the owner (a deployment runs as a service account and the KBs are the
    deployer's). ``enabled`` is asked on every lookup.
    """
    global _shared_kb_for_run_enabled  # noqa: PLW0603 - process-wide extension registration
    _shared_kb_for_run_enabled = enabled


async def get_shared_for_run(user_id: UUID, name: str, action: str) -> KnowledgeBaseRecord | None:
    """Find the KB called ``name`` that ``user_id`` does not own but may ``action`` through a share.

    Call it after the owner lookup missed. ``None`` when nothing is registered, authorization is off, or no candidate
    allows ``action`` (so a read share does not open ingestion). Two allowed candidates are refused as ambiguous
    rather than picking one.
    """
    if _shared_kb_for_run_enabled is None or not _shared_kb_for_run_enabled():
        return None
    from langflow.services.auth.context import current_auth_context_for_authz
    from langflow.services.deps import get_authorization_service

    authz = get_authorization_service()
    if not (await authz.is_enabled() and await authz.supports_cross_user_fetch()):
        return None
    allowed = [
        candidate
        for candidate in await list_by_name(name)
        if candidate.user_id != user_id
        and await authz.enforce(
            user_id=user_id,
            domain="*",
            obj=f"knowledge_base:{candidate.id}",
            act=action,
            context={**current_auth_context_for_authz(), "is_superuser": False},
        )
    ]
    if len(allowed) > 1:
        msg = f"Several knowledge bases named '{name}' are shared with this identity; use an owned one with that name."
        raise ValueError(msg)
    return allowed[0] if allowed else None


async def get_backends_for_names(names: list[str]) -> dict[str, tuple[str, dict]]:
    """Return ``{name: (backend_type, backend_config)}`` for KB names in one query.

    Used to enrich Memory Base list/read responses with the backing KB's
    vector-store backend without an N+1 per-item lookup. ``backend_config`` is
    included so callers can distinguish Chroma Local from Chroma Cloud (both are
    stored as ``backend_type="chroma"``; the discriminator is
    ``backend_config["mode"] == "cloud"``); it carries only variable *names* and
    routing flags, never secrets.

    Keyed by name alone: Memory Base ``kb_name``s carry a random suffix so they
    are globally unique, which also lets this resolve shared (cross-user) Memory
    Bases. Missing names are absent from the map; callers default to
    ``("chroma", {})``.
    """
    if not names:
        return {}
    async with session_scope() as session:
        stmt = select(
            KnowledgeBaseRecord.name,
            KnowledgeBaseRecord.backend_type,
            KnowledgeBaseRecord.backend_config,
        ).where(KnowledgeBaseRecord.name.in_(names))  # type: ignore[attr-defined]
        result = await session.exec(stmt)
        return {
            name: (backend_type or "chroma", backend_config or {})
            for name, backend_type, backend_config in result.all()
        }


async def list_by_user(user_id: UUID) -> list[KnowledgeBaseRecord]:
    """Return all KBs for ``user_id`` (newest first)."""
    async with session_scope() as session:
        stmt = (
            select(KnowledgeBaseRecord)
            .where(KnowledgeBaseRecord.user_id == user_id)
            .order_by(KnowledgeBaseRecord.created_at.desc())  # type: ignore[attr-defined]
        )
        result = await session.exec(stmt)
        return list(result.all())


async def list_owned_or_visible(
    user_id: UUID,
    visibility: ResourceVisibilityScope,
) -> list[KnowledgeBaseRecord]:
    """Return KB rows owned by ``user_id`` or visible through a supported scope."""
    from langflow.services.authorization.listing import restrict_to_owned_or_visible_scope

    async with session_scope() as session:
        # KnowledgeBaseRecord has no canonical workspace/project columns, so
        # domain-only grants intentionally remain owner-scoped.
        stmt = restrict_to_owned_or_visible_scope(
            select(KnowledgeBaseRecord),
            id_column=KnowledgeBaseRecord.id,
            owner_clause=KnowledgeBaseRecord.user_id == user_id,
            visibility=visibility,
        ).order_by(KnowledgeBaseRecord.created_at.desc())  # type: ignore[attr-defined]
        result = await session.exec(stmt)
        return list(result.all())


async def backfill_all_users_from_disk(
    *,
    kb_root: Path | None = None,
    username: str | None = None,
    dry_run: bool = False,
) -> int:
    """Adopt KB directories that have no ``knowledge_base`` row.

    Legacy-recovery only. The ``knowledge_base`` row is the sole authority for KB
    metadata and nothing in the steady-state code path reads the on-disk
    ``embedding_metadata.json`` sidecar any more, so this exists purely to adopt
    directories written by a Langflow version that predates that change. It is
    opt-in at startup (``LANGFLOW_KB_DISK_RECONCILE_ENABLED``) and available on
    demand as ``langflow reconcile-kb-from-disk``.

    ``username`` narrows the scan to a single account — the usual shape of a
    real recovery ("this user's KBs vanished after the upgrade"). ``dry_run``
    reports what would be adopted without writing.

    Returns the number of rows inserted (or that would be inserted, under
    ``dry_run``). Never raises for per-user failures.
    """
    from langflow.api.utils.kb_helpers import KBStorageHelper
    from langflow.api.utils.migration_pause import writes_paused
    from langflow.services.database.models.user.model import User

    if not dry_run and await writes_paused():
        return 0
    effective_root = kb_root or KBStorageHelper.get_root_path()
    if not effective_root.exists():
        return 0

    async with session_scope() as session:
        stmt = select(User)
        if username:
            stmt = stmt.where(User.username == username)
        users = list((await session.exec(stmt)).all())

    inserted = 0
    for user in users:
        kb_user_root = effective_root / user.username
        if not kb_user_root.exists():
            continue
        try:
            inserted += await backfill_from_disk(
                user_id=user.id,
                kb_user_root=kb_user_root,
                dry_run=dry_run,
            )
        except Exception as exc:  # noqa: BLE001
            await logger.awarning(
                "knowledge-base disk reconciliation failed for user %s: %s",
                user.username,
                exc,
            )

    return inserted


async def backfill_memory_base_rows() -> int:
    """Ensure every Memory Base has a backing ``knowledge_base`` row.

    Memory Bases are DB-driven: their backend + embedding config resolve from the
    ``knowledge_base`` row, never an on-disk sidecar. Memory Bases created before
    that row existed have only a ``memory_base`` row, so this startup reconcile
    creates the missing ``knowledge_base`` row from the ``memory_base`` table
    itself — no disk access, so it works on a replica whose filesystem never held
    the KB directory.

    Only Memory Bases *lacking* a ``knowledge_base`` row are fetched (a single
    ``NOT EXISTS`` query), so after the first run this returns zero rows and does
    almost nothing — startup cost is proportional to the backlog, not the total
    Memory Base count. ``backend_type="chroma"`` with empty config is the correct
    reconstruction: a Memory Base with no row predates the backend selector, when
    every Memory Base was local Chroma, and the ``memory_base`` table records no
    backend to recover. Memory Bases created through the selector get their real
    backend from ``_create_kb_record_for_memory_base`` and never reach this path.

    Returns the number of rows inserted. Never raises — per-MB failures are logged
    and skipped so one bad row doesn't block startup.
    """
    from sqlalchemy import exists

    from langflow.api.utils.migration_pause import writes_paused
    from langflow.services.database.models.memory_base.model import MemoryBase
    from langflow.services.memory_base.embedding_helpers import infer_embedding_provider

    if await writes_paused():
        return 0
    # Fetch only Memory Bases with no matching knowledge_base row (by owner + name).
    orphan_stmt = (
        select(MemoryBase)
        .where(MemoryBase.kb_name != "")
        .where(
            ~exists(
                select(KnowledgeBaseRecord.id)
                .where(KnowledgeBaseRecord.user_id == MemoryBase.user_id)
                .where(KnowledgeBaseRecord.name == MemoryBase.kb_name)
            )
        )
    )
    async with session_scope() as session:
        orphans = list((await session.exec(orphan_stmt)).all())

    inserted = 0
    for mb in orphans:
        try:
            provider = infer_embedding_provider(mb.embedding_model)
            await create_record(
                user_id=mb.user_id,
                name=mb.kb_name,
                model_selection={"name": mb.embedding_model, "provider": provider},
                backend_type="chroma",
                backend_config={},
                source_types=["memory"],
            )
            inserted += 1
        except Exception as exc:  # noqa: BLE001
            await logger.aerror("memory-base backfill: failed to upsert KB row for %s: %s", mb.kb_name, exc)

    return inserted


async def update_stats(
    record_id: UUID,
    *,
    chunks: int | None = None,
    words: int | None = None,
    characters: int | None = None,
    size_bytes: int | None = None,
    source_types: list[str] | None = None,
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
    separator: str | None | _UnsetType = _UNSET,
) -> None:
    """Refresh the cached aggregates + chunker settings after an ingestion run.

    Silently returns if the row is missing — the row may have been
    deleted between the ingestion start and the finalize call; we
    don't want that to fail the run.
    """
    from langflow.services.knowledge_base_storage.runtime import chunks_to_record, operation

    if await get_by_id(record_id) is None:
        return
    async with operation(record_id) as current:
        chunks = await chunks_to_record(current, chunks)
        async with session_scope() as session:
            row = await session.get(KnowledgeBaseRecord, record_id)
            if row is None:
                await logger.awarning("knowledge_base row %s missing on update_stats; skipping", record_id)
                return
            if chunks is not None:
                row.chunks = chunks
            if words is not None:
                row.words = words
            if characters is not None:
                row.characters = characters
            if size_bytes is not None:
                row.size_bytes = size_bytes
            if source_types is not None:
                row.source_types = sorted(set(source_types))
            if chunk_size is not None:
                row.chunk_size = chunk_size
            if chunk_overlap is not None:
                row.chunk_overlap = chunk_overlap
            if not isinstance(separator, _UnsetType):
                row.separator = separator
            row.updated_at = datetime.now(timezone.utc)
            session.add(row)
            await session.commit()


async def update_status(
    record_id: UUID,
    *,
    status: KnowledgeBaseStatus,
    failure_reason: str | None = None,
) -> None:
    """Persist the KB ingestion status and refresh its activity timestamp."""
    from langflow.services.knowledge_base_storage.runtime import operation

    if await get_by_id(record_id) is None:
        return
    async with operation(record_id), session_scope() as session:
        row = await session.get(KnowledgeBaseRecord, record_id)
        if row is None:
            return
        row.status = status.value
        row.failure_reason = failure_reason
        row.updated_at = datetime.now(timezone.utc)
        session.add(row)
        await session.commit()


async def update_column_config(
    record_id: UUID,
    column_config: list[dict[str, Any]],
) -> None:
    """Persist the KB's source metadata column configuration."""
    from langflow.services.knowledge_base_storage.runtime import operation

    if await get_by_id(record_id) is None:
        return
    async with operation(record_id), session_scope() as session:
        row = await session.get(KnowledgeBaseRecord, record_id)
        if row is None:
            return
        row.column_config = column_config
        row.updated_at = datetime.now(timezone.utc)
        session.add(row)
        await session.commit()


async def _cancel_inflight_ingestion_for_kb(
    *,
    kb_name: str,
    asset_id: UUID,
    job_service: JobService,
) -> None:
    """Cancel queued / in-progress ingestion jobs for the named KB.

    Transitions every job with ``asset_type='knowledge_base'`` and
    ``status in (QUEUED, IN_PROGRESS)`` to ``CANCELLED``. The ingestion polls
    :func:`KBIngestionHelper.is_job_cancelled` between batches and bails out via
    :class:`IngestionCancelledError` to stop unnecessary work promptly.

    Cancellation is best-effort. The deletion path independently fences the KB,
    drains guarded storage operations, and persists a SQLite tombstone or drops
    the remote collection before removing routing. Cancellation failure cannot
    allow an old writer to recreate deleted SQLite storage.

    Not filtered by user: ``asset_id`` is the KB row the caller is already
    authorized to delete, and a collaborator's run on a shared KB must stop
    too, or it keeps writing into the deleted KB's storage.
    """
    try:
        cancelled = await job_service.cancel_in_flight_jobs_by_asset(
            asset_id=asset_id,
            asset_type="knowledge_base",
        )
    except Exception as exc:  # noqa: BLE001
        await logger.awarning("Cancel-on-delete failed for KB %s: %s", kb_name, exc)
        return

    if cancelled:
        await logger.ainfo(
            "Cancelled %d in-flight ingestion job(s) before deleting KB '%s'",
            len(cancelled),
            kb_name,
        )


def _record_deletion_context(
    record: KnowledgeBaseRecord, *, via: str, session: AsyncSession | None = None
) -> DeletionContext:
    return DeletionContext(
        resource=RESOURCE_KNOWLEDGE_BASE,
        resource_id=record.id,
        owner_id=record.user_id,
        name=record.name,
        via=via,
        session=session,
    )


async def prepare_record_deletion(
    record: KnowledgeBaseRecord, *, via: str = VIA_REQUEST, session: AsyncSession | None = None
) -> DeletionContext:
    """Run the guard before a caller cancels ingestion, fences storage, or removes the row."""
    context = _record_deletion_context(record, via=via, session=session)
    await run_pre_deletion_hooks(context)
    return replace(context, session=None)


async def discard_provisioned_record(record_id: UUID) -> None:
    """Compensate a failed create for the exact KB UUID allocated by that attempt."""
    record = await get_by_id(record_id)
    if record is not None:
        await delete_prepared_record(record, _record_deletion_context(record, via=VIA_CASCADE))


async def delete_record(record_id: UUID, *, via: str = VIA_REQUEST, job_service: JobService | None = None) -> None:
    """Guard the delete, drain writers, and tombstone storage before removing authoritative routing."""
    record = await get_by_id(record_id)
    if record is None:
        return
    context = await prepare_record_deletion(record, via=via)
    await delete_prepared_record(record, context, job_service=job_service)


async def delete_prepared_record(
    record: KnowledgeBaseRecord, context: DeletionContext, *, job_service: JobService | None = None
) -> None:
    """Delete a record whose guard already ran and notify the plugin once its routing row commits."""
    from langflow.services.knowledge_base_storage.runtime import delete_storage_for_record, operation

    record_id = record.id
    if job_service is not None:
        await _cancel_inflight_ingestion_for_kb(kb_name=record.name, asset_id=record_id, job_service=job_service)
    await delete_storage_for_record(record, via=context.via)
    removed = False
    async with operation(record_id, allowed_states=("deleted",)), session_scope() as session:
        row = await session.get(KnowledgeBaseRecord, record_id)
        if row is not None:
            await session.delete(row)
            await session.commit()
            removed = True
    if removed:
        await run_post_deletion_hooks(context)


async def delete_by_user_and_name(user_id: UUID, name: str) -> None:
    """Retire the matching owner-scoped knowledge base when it exists."""
    record = await get_by_user_and_name(user_id, name)
    if record is not None:
        await delete_record(record.id)


async def read_metadata(
    *,
    user_id: UUID,
    name: str,
    kb_path: Path,
) -> dict[str, Any]:
    """Return KB metadata, preferring the DB row over the JSON file.

    Older KBs that pre-date Phase 1.5 (or were created by an older
    service version during the rollout) may only exist on disk —
    ``load_metadata_from_disk`` is the fallback. When both sources
    exist, the DB wins: it's the authoritative copy going forward.
    """
    record = await get_by_user_and_name(user_id, name)
    if record is not None:
        return record_to_metadata_dict(record)

    return load_metadata_from_disk(kb_path)


def record_to_metadata_dict(record: KnowledgeBaseRecord) -> dict[str, Any]:
    """Serialize a row into the legacy JSON-file shape.

    Matches the key set the API routes and the frontend expect, so the
    row can back the response shape without a parallel consumer refactor.
    """
    status = record.status
    if status == KnowledgeBaseStatus.READY.value and record.chunks <= 0:
        status = "empty"

    return {
        "id": str(record.id),
        "name": record.name,
        # Flat fields are derived views over ``model_selection`` — kept
        # in the response shape for API back-compat (the frontend reads
        # ``embedding_provider`` / ``embedding_model`` as flat keys),
        # but the canonical source of truth is ``model_selection``.
        "embedding_provider": get_embedding_provider(record.model_selection),
        "embedding_model": get_embedding_model(record.model_selection),
        "model_selection": record.model_selection or None,
        "chunk_size": record.chunk_size,
        "chunk_overlap": record.chunk_overlap,
        "separator": record.separator,
        "column_config": record.column_config,
        "backend_type": record.backend_type,
        "backend_config": record.backend_config,
        "storage_state": record.storage_state,
        "storage_generation": record.storage_generation,
        "active_migration_id": str(record.active_migration_id) if record.active_migration_id else None,
        "chunks": record.chunks,
        "words": record.words,
        "characters": record.characters,
        "size": record.size_bytes,
        "source_types": record.source_types,
        "status": status,
        "failure_reason": record.failure_reason,
        "avg_chunk_size": round(record.characters / record.chunks, 1) if record.chunks > 0 else 0.0,
    }


def load_metadata_from_disk(kb_path: Path) -> dict[str, Any]:
    """Read ``embedding_metadata.json`` from ``kb_path``.

    Extracted so the backfill + fallback paths share a single parser.
    Returns an empty dict when the file is missing or malformed —
    callers treat that as "no DB row yet" and either backfill or emit
    a 404.
    """
    metadata_file = kb_path / "embedding_metadata.json"
    if not metadata_file.exists():
        return {}
    try:
        return json.loads(metadata_file.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        logger.debug("Failed to read KB metadata file %s: %s", metadata_file, exc)
        return {}


async def backfill_from_disk(
    *,
    user_id: UUID,
    kb_user_root: Path,
    dry_run: bool = False,
) -> int:
    """Create missing ``knowledge_base`` rows for existing KB directories.

    Legacy-recovery only — see :func:`backfill_all_users_from_disk`. This is the
    one remaining reader of the on-disk ``embedding_metadata.json`` sidecar, and
    it runs only when an operator asks for it.

    ``dry_run`` counts what would be adopted without writing any rows.

    Returns the number of rows inserted. Never raises — failures are
    logged and skipped so one malformed KB directory doesn't block the
    rest.
    """
    if not kb_user_root.exists():
        return 0

    from langflow.api.utils.kb_helpers import KBStorageHelper
    from langflow.services.knowledge_base_storage.coordinator import _is_retired_source

    inserted = 0
    for kb_dir in kb_user_root.iterdir():
        if not kb_dir.is_dir() or kb_dir.name.startswith("."):
            continue

        # Skip directories carrying the ``.kb_deleted`` sentinel: their DB
        # row was intentionally deleted but the bytes could not be removed
        # (typically a Windows Chroma SQLite lock).  Without this check the
        # next startup re-inserts the row and the deleted KB reappears.
        if KBStorageHelper.is_kb_dir_deleted(kb_dir):
            continue

        name = kb_dir.name
        existing = await get_by_user_and_name(user_id, name)
        if existing is not None:
            continue

        # A successful upgrade retains the original source and sidecar for
        # rollback. Its durable binding outlives routing-row deletion, so every
        # recovery entrypoint must consult it before adopting that source again.
        try:
            relative = (Path(kb_user_root.name) / kb_dir.name).as_posix()
            if await asyncio.to_thread(_is_retired_source, relative, root=kb_user_root.parent):
                continue
        except Exception as exc:  # noqa: BLE001 - uncertain retirement must never resurrect storage
            await logger.aerror("backfill: cannot verify retirement for %s: %s", kb_dir, exc)
            continue

        metadata = load_metadata_from_disk(kb_dir)
        if not metadata:
            # Unreadable metadata: skip. A subsequent ingestion will
            # rewrite the file and the next backfill will pick it up.
            continue

        try:
            model_selection = _normalize_model_selection(metadata.get("model_selection"))
            record_id = _coerce_uuid(metadata.get("id")) or uuid4()
            # ``backend_type``/``backend_config`` are persisted by
            # ``create_knowledge_base`` into ``embedding_metadata.json``
            # precisely so a later backfill can reconstruct the correct
            # routing. Fall back to "chroma" only when the file
            # predates the multi-backend change (legacy KBs).
            backend_type = str(metadata.get("backend_type") or "chroma")
            backend_config_raw = metadata.get("backend_config") or {}
            backend_config = backend_config_raw if isinstance(backend_config_raw, dict) else {}
            # Synthesise ``model_selection`` from legacy flat fields
            # when the on-disk metadata predates the unified-models
            # work. Reuse :func:`infer_embedding_provider` (#12417) so
            # backfilled rows get a non-"Unknown" provider whenever the
            # model name is recognizable
            # (e.g. ``text-embedding-3-small`` → ``OpenAI``).
            normalized_selection = _normalize_model_selection(model_selection)
            if not normalized_selection:
                embedding_model_raw = str(metadata.get("embedding_model") or "")
                provider_raw = str(metadata.get("embedding_provider") or "Unknown")
                if provider_raw == "Unknown" and embedding_model_raw:
                    provider_raw = infer_embedding_provider(embedding_model_raw)
                if embedding_model_raw or provider_raw != "Unknown":
                    normalized_selection = {
                        "name": embedding_model_raw,
                        "provider": provider_raw,
                    }

            if not dry_run:
                await create_record(
                    user_id=user_id,
                    name=name,
                    model_selection=normalized_selection,
                    chunk_size=int(metadata.get("chunk_size") or 1000),
                    chunk_overlap=int(metadata.get("chunk_overlap") or 200),
                    separator=metadata.get("separator"),
                    column_config=metadata.get("column_config") or [],
                    backend_type=backend_type,
                    backend_config=backend_config,
                    chunks=_coerce_int(metadata.get("chunks"), default=0),
                    words=_coerce_int(metadata.get("words"), default=0),
                    characters=_coerce_int(metadata.get("characters"), default=0),
                    size_bytes=_coerce_int(metadata.get("size_bytes", metadata.get("size")), default=0),
                    source_types=_coerce_source_types(metadata.get("source_types")),
                    record_id=record_id,
                )
            inserted += 1
        except Exception as exc:  # noqa: BLE001
            await logger.aerror("backfill: failed to upsert KB %s/%s: %s", user_id, name, exc)

    return inserted


def _normalize_model_selection(raw) -> dict[str, Any]:
    """Collapse a model_selection to its canonical single-dict form."""
    if raw is None:
        return {}
    if isinstance(raw, list):
        return raw[0] if raw else {}
    if isinstance(raw, dict):
        return raw
    return {}


def _coerce_uuid(value) -> UUID | None:
    """Safely coerce a mixed-type value to ``UUID`` or ``None``."""
    if value is None:
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None


def _coerce_int(value, *, default: int) -> int:
    """Safely coerce metadata counters from legacy JSON into non-negative ints."""
    try:
        coerced = int(value)
    except (TypeError, ValueError):
        return default
    return max(coerced, 0)


def _coerce_source_types(value) -> list[str]:
    """Normalize legacy source type metadata into a stable list of strings."""
    if not isinstance(value, list):
        return []
    return sorted({str(item) for item in value if str(item).strip()})
