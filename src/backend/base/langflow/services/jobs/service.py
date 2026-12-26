"""Job service for managing workflow job status and tracking."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Sequence

    from sqlalchemy.sql.elements import ColumnElement
    from sqlmodel.ext.asyncio.session import AsyncSession

    from langflow.services.auth.context import AuthCredentialContext
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from lfx.graph.exceptions import GraphPausedException
from lfx.observability import inject_trace_carrier
from sqlalchemy import and_, false, or_, update
from sqlalchemy.exc import DataError, DBAPIError, IntegrityError, OperationalError, StatementError
from sqlalchemy.pool import StaticPool
from sqlmodel import col, func, select

from langflow.services.base import Service
from langflow.services.database.models.jobs.crud import (
    get_latest_jobs_by_asset_ids,
    update_job_status,
)
from langflow.services.database.models.jobs.metrics import archive_retention_metrics, prepare_retention_metrics
from langflow.services.database.models.jobs.model import (
    ExecutionSignal,
    Job,
    JobCheckpoint,
    JobEvent,
    JobStatus,
    JobType,
    SignalType,
)
from langflow.services.database.session import NoopSession
from langflow.services.deps import get_db_service, session_scope
from langflow.services.jobs.exceptions import (
    HUMAN_INPUT_REQUIRED_EVENT,
    DuplicateJobError,
    JobNotClaimable,
    PauseRequested,
)

# Bounded retries for append_event's optimistic seq assignment — contention is at most a
# couple of concurrent appenders per job (worker + orphan sweep, or scaled-out processes).
_APPEND_EVENT_MAX_RETRIES = 50

# Micro-batching window for append_event: calls made within this many seconds of each
# other (across any jobs) share DB round trips instead of each opening its own
# session_scope() (pool checkout). Durable agent runs stream one event per step/token,
# so a fresh checkout per event is the dominant source of connection churn for chatty
# runs. The caller's contract is unchanged -- append_event still awaits and returns the
# real, gap-free seq -- only the number of connection checkouts changes. Only paid when
# another append is already queued when this one takes over as window owner -- a lone
# append has nothing to batch with, so it flushes immediately instead of waiting it out.
_APPEND_EVENT_BATCH_WINDOW_S = 0.01


class _PendingAppend:
    """One queued append_event call, waiting on its assigned seq."""

    __slots__ = ("event_type", "future", "job_id", "payload")

    def __init__(self, job_id: UUID, event_type: str, payload: dict, future: asyncio.Future[int]) -> None:
        self.job_id = job_id
        self.event_type = event_type
        self.payload = payload
        self.future = future


# Statuses that mean the run is over and the row is retention-eligible. Every
# other status (QUEUED, IN_PROGRESS, SUSPENDED) is live work: a SUSPENDED run
# is waiting on a human who may answer weeks later, so age never makes it
# eligible.
_RETAINABLE_STATUSES = (JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED, JobStatus.TIMED_OUT)

# Floor for a keep-alive's heartbeat interval, matching the background runner's,
# so a tiny configured interval cannot turn heartbeats into a write loop.
_MIN_HEARTBEAT_INTERVAL_S = 0.1


def _lease_guard(expected_lease: tuple[str | None, str | None]) -> ColumnElement[bool]:
    """Match the exact lease observed before a read-modify-write transition."""
    owner, heartbeat_at = expected_lease
    owner_expr = col(Job.job_metadata)["owner"].as_string()
    heartbeat_expr = col(Job.job_metadata)["heartbeat_at"].as_string()
    return and_(
        owner_expr.is_(None) if owner is None else owner_expr == owner,
        heartbeat_expr.is_(None) if heartbeat_at is None else heartbeat_expr == heartbeat_at,
    )


def _unwrap_pause_payload(payload: dict | None) -> dict | None:
    """Return the raw pause request, unwrapping the wire adapter's envelope.

    The pause event is persisted as the wire frame the runner saw: the langflow
    adapter nests the raw request under ``data``, AG-UI under a ``CustomEvent``'s
    ``value``. Consumers (resume single-use, timeout reroute, allowed-decision
    gate) read ``request_id``/``timeout_seconds``/``allowed_decisions`` at the top
    level, so peel one envelope layer when the payload is wrapped.
    """
    if not isinstance(payload, dict) or "request_id" in payload:
        return payload
    for key in ("value", "data"):
        inner = payload.get(key)
        if isinstance(inner, dict) and "request_id" in inner:
            return inner
    return payload


class JobService(Service):
    """Service for managing workflow jobs."""

    name = "jobs_service"

    def __init__(self):
        """Initialize the job service."""
        # Process-unique owner stamped on the heartbeat of jobs this process keeps alive.
        self._owner = f"jobs:{os.getpid()}:{uuid4().hex[:8]}"
        self._keep_alives: dict[UUID, tuple[asyncio.Task, asyncio.Event]] = {}
        self.set_ready()
        self._append_queue: list[_PendingAppend] = []
        self._append_lock: asyncio.Lock | None = None
        self._append_lock_loop: asyncio.AbstractEventLoop | None = None
        self._metadata_lock: asyncio.Lock | None = None
        self._metadata_lock_loop: asyncio.AbstractEventLoop | None = None

    def _single_connection_lock(self) -> asyncio.Lock:
        """Keep concurrent metadata transactions off the same SQLite connection."""
        loop = asyncio.get_running_loop()
        if self._metadata_lock is None or self._metadata_lock_loop is not loop:
            self._metadata_lock = asyncio.Lock()
            self._metadata_lock_loop = loop
        return self._metadata_lock

    @contextlib.asynccontextmanager
    async def _job_for_metadata_update(
        self, job_id: UUID, *, heartbeat_pool: bool = False
    ) -> AsyncIterator[tuple[AsyncSession, Job | None]]:
        """Lock before reading metadata and hold the lock through commit."""
        scope = get_db_service().session_scope_for_heartbeat if heartbeat_pool else session_scope
        async with contextlib.AsyncExitStack() as locks, scope() as session:
            if isinstance(session, NoopSession):
                yield session, None
                return
            bind = session.get_bind()
            if bind.dialect.name == "sqlite":
                if isinstance(bind.pool, StaticPool):
                    await locks.enter_async_context(self._single_connection_lock())
                else:
                    # Reserve SQLite's writer before reading, including across worker processes.
                    await session.exec(update(Job).where(false()).values(job_id=Job.job_id))
            elif bind.dialect.name == "postgresql":
                # A writer waiting on the row must see the preceding writer's commit.
                await session.connection(execution_options={"isolation_level": "READ COMMITTED"})
            yield session, await session.get(Job, job_id, with_for_update=True)

    def _bind_append_lock(self) -> asyncio.Lock:
        """Return the append lock, rebinding it to the currently running loop if needed.

        This service is a service-manager singleton and can outlive the event loop it
        was first used on (e.g. a new loop per test in the real-service suite; in
        production there is only ever one loop for the process's life, so this binds
        once and never again). asyncio.Lock caches the loop it first acquired on and
        raises "bound to a different event loop" if reused from another one, so a stale
        lock must be replaced rather than reused. Anything still in the queue was queued
        against a loop that's gone and can never be flushed, so it's dropped with it.
        """
        loop = asyncio.get_running_loop()
        if self._append_lock is None or self._append_lock_loop is not loop:
            self._append_queue = []
            self._append_lock = asyncio.Lock()
            self._append_lock_loop = loop
        return self._append_lock

    async def get_jobs_by_flow_id(
        self, flow_id: UUID | str, user_id: UUID, page: int = 1, page_size: int = 10
    ) -> list[Job]:
        """Get jobs for a specific flow with pagination, filtered by user.

        Args:
            flow_id: The flow ID to filter jobs by
            user_id: The user ID to enforce ownership
            page: Page number (1-indexed)
            page_size: Number of jobs per page

        Returns:
            List of Job objects for the specified flow
        """
        if isinstance(flow_id, str):
            flow_id = UUID(flow_id)

        async with session_scope() as session:
            stmt = (
                select(Job)
                .where(Job.flow_id == flow_id)
                .where((Job.user_id == user_id) | (Job.user_id.is_(None)))
                .order_by(col(Job.created_timestamp).desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            result = await session.exec(stmt)
            return list(result.all())

    async def get_job_by_job_id(self, job_id: UUID | str, user_id: UUID | None = None) -> Job | None:
        """Get job for a specific job ID.

        Args:
            job_id: The job ID to filter jobs by
            user_id: When provided, restricts the result to jobs owned by this user
                or legacy jobs with no owner (user_id IS NULL).

        Returns:
            Job object for the specified job ID, or None if not found or not accessible
        """
        if isinstance(job_id, str):
            job_id = UUID(job_id)

        async with session_scope() as session:
            stmt = select(Job).where(Job.job_id == job_id)
            if user_id:
                stmt = stmt.where((Job.user_id == user_id) | (Job.user_id.is_(None)))
            result = await session.exec(stmt)
            return result.first()

    async def create_job(
        self,
        job_id: UUID,
        flow_id: UUID,
        job_type: JobType = JobType.WORKFLOW,
        asset_id: UUID | None = None,
        asset_type: str | None = None,
        user_id: UUID | None = None,
        dedupe_key: str | None = None,
        end_user_id: str | None = None,
        initial_metadata: dict | None = None,
        status: JobStatus = JobStatus.QUEUED,
        *,
        heartbeat: bool = False,
    ) -> Job:
        """Create a new job record, QUEUED unless ``status`` says otherwise.

        Args:
            job_id: The job ID
            flow_id: The flow ID
            user_id: The user ID
            job_type: The job type
            asset_id: The asset ID
            asset_type: The asset type
            user_id: The user ID who owns this job
            dedupe_key: Optional idempotency key to prevent duplicate jobs for the same batch
            end_user_id: Serving-plane end-user id (the gateway header) this run belongs to,
                or None for editor / anonymous / feature-off runs. Recorded in
                ``job_metadata['end_user_id']`` (no schema change) — ``user_id`` stays the
                executing service account so re-enqueue/resume can still fetch the SID-owned
                flow, while status/stop/resume isolate on this end-user key. See F8.
            initial_metadata: Metadata that must be committed atomically with the QUEUED
                row. The background workflow facade uses this for its replay request and
                encrypted override envelope so a worker can never claim a partially
                initialized job.
            status: Initial status. A caller that starts the run right away, in the same
                request, passes IN_PROGRESS and calls ``execute_with_status`` with
                ``mark_in_progress=False``, which saves the QUEUED -> IN_PROGRESS UPDATE.
                Leave it QUEUED for anything a worker or the startup sweep may pick up:
                the sweep re-enqueues QUEUED workflow rows.
            heartbeat: Insert the row already heartbeated by this process, so it is live
                before ``start_keep_alive`` takes over. For a run this process starts
                right away and keeps alive itself.

        Returns:
            Created Job object
        """
        if isinstance(job_id, str):
            job_id = UUID(job_id)

        if isinstance(flow_id, str):
            flow_id = UUID(flow_id)

        async with session_scope() as session:
            if dedupe_key is not None:
                dialect = session.get_bind().dialect.name
                if dialect == "postgresql":
                    # A waiting creator must see the previous creator's commit, even when
                    # the engine defaults to REPEATABLE READ. This fresh, owned transaction
                    # alone uses READ COMMITTED; the pooled connection's default is restored.
                    await session.connection(execution_options={"isolation_level": "READ COMMITTED"})
                    lock_key = int.from_bytes(
                        hashlib.sha256(f"langflow.job.dedupe:{user_id}:{dedupe_key}".encode()).digest()[:8],
                        "big",
                        signed=True,
                    )
                    await session.exec(select(func.pg_advisory_xact_lock(lock_key)))
                elif dialect == "sqlite":
                    # Reserve SQLite's writer before reading. No rows change, but the
                    # reservation prevents another creator from passing the same check.
                    # Unlike BEGIN IMMEDIATE, this also works with an explicit BEGIN.
                    await session.exec(update(Job).where(false()).values(job_id=Job.job_id))

                # Why: scope uniqueness to the owner — a client-controlled idempotency_key flows into
                # dedupe_key, so a global count would let user A collide with / DoS user B's key (and leak
                # its existence). Ownerless rows (single-tenant AUTO_LOGIN, user_id None) share one space.
                stmt = (
                    select(func.count())
                    .select_from(Job)
                    .where(Job.dedupe_key == dedupe_key)
                    # SUSPENDED included so retrying the same key while a run is paused at a HITL node
                    # cannot bypass dedupe and launch a second concurrent execution that races the resume.
                    .where(
                        col(Job.status).in_(
                            [JobStatus.QUEUED, JobStatus.IN_PROGRESS, JobStatus.SUSPENDED, JobStatus.COMPLETED]
                        )
                    )
                )
                stmt = (
                    stmt.where(Job.user_id == user_id)
                    if user_id is not None
                    else stmt.where(col(Job.user_id).is_(None))
                )
                result = await session.exec(stmt)
                if result.one() > 0:
                    msg = f"A non-retryable job with dedupe_key={dedupe_key!r} already exists"
                    raise DuplicateJobError(msg)

            from langflow.services.jobs.api_key_authorization import stamp_api_key_job_authorization

            metadata = await stamp_api_key_job_authorization(
                session,
                metadata=dict(initial_metadata or {}),
                flow_id=flow_id,
                job_type=job_type,
                asset_id=asset_id,
                asset_type=asset_type,
            )
            if end_user_id:
                metadata["end_user_id"] = end_user_id
            if heartbeat:
                metadata.update(self._heartbeat_stamp())
            job = Job(
                job_id=job_id,
                flow_id=flow_id,
                status=status,
                type=job_type,
                asset_id=asset_id,
                asset_type=asset_type,
                user_id=user_id,
                dedupe_key=dedupe_key,
                # Job-owned context is stamped atomically with the insert. A later shallow
                # update_job_metadata preserves what is already on the row.
                #
                # The end user, so serving rows carry who the run was for.
                #
                # The trace carrier, because the queued run happens after this request returns,
                # in a worker that may be a different process, so contextvars cannot carry the
                # trace there. Written once, here, and never rewritten: job_metadata is saved
                # back whole, and a second writer on the pause path would race this one.
                #
                # Still None when neither applies, so non-serving untraced rows stay
                # byte-identical to what they were.
                job_metadata=inject_trace_carrier(metadata) or None,
            )
            session.add(job)
            await session.flush()
            return job

    async def update_job_status(
        self, job_id: UUID, status: JobStatus, *, finished_timestamp: bool = False
    ) -> Job | None:
        """Update job status and optionally set finished timestamp.

        Args:
            job_id: The job ID to update
            status: New status value
            finished_timestamp: If True, set finished_timestamp to current time

        Returns:
            Updated Job object or None if not found
        """
        async with session_scope() as session:
            finished_at = datetime.now(timezone.utc) if finished_timestamp else None
            return await update_job_status(session, job_id, status, finished_timestamp=finished_at)

    async def update_job_metadata(
        self,
        job_id: UUID,
        patch: dict,
        *,
        replace: bool = False,
    ) -> Job | None:
        """Merge ``patch`` into ``job.job_metadata`` (or replace it).

        Domain-owned per-job context lives here — KB ingestion writes
        counters and per-item outcomes, workflow runs can record their
        own keys, etc. The wrapped coroutine inside
        ``execute_with_status`` calls this as it makes progress so the
        UI can read partial state without waiting for the job to
        finish.

        Args:
            job_id: The job ID to update.
            patch: Top-level keys to merge into the existing dict. Keys
                in ``patch`` overwrite same-named keys on the existing
                row; nested dicts are NOT deep-merged — callers that
                want deep-merge semantics should read, merge, and pass
                the full result.
            replace: When ``True``, replace ``job_metadata`` outright
                instead of merging. Use when the caller is the sole
                writer and wants a known-shape blob (e.g. KB ingestion
                finalize).

        Returns:
            The updated Job, or ``None`` if the row does not exist.
        """
        # Locked read: ``suspend_job`` rewrites the same column, and a stale snapshot written last would undo it.
        async with self._job_for_metadata_update(job_id) as (session, job):
            if job is None:
                return None
            from langflow.services.jobs.api_key_authorization import preserve_api_key_job_authorization

            job.job_metadata = preserve_api_key_job_authorization(job.job_metadata, patch, replace=replace)
            session.add(job)
            await session.flush()
            return job

    async def append_job_metadata_item(self, job_id: UUID, key: str, item: dict) -> Job | None:
        """Append ``item`` to the list at ``job.job_metadata[key]``, reading and writing under one row lock.

        Two overlapping appends, or an append racing ``suspend_job``, each see the other's change instead of
        replacing it from a stale read. Returns the updated Job, or ``None`` if the row does not exist.
        """
        from langflow.services.jobs.api_key_authorization import preserve_api_key_job_authorization

        async with self._job_for_metadata_update(job_id) as (session, job):
            if job is None:
                return None
            current = (job.job_metadata or {}).get(key) or []
            job.job_metadata = preserve_api_key_job_authorization(job.job_metadata, {key: [*current, item]})
            session.add(job)
            await session.flush()
            return job

    async def suspend_job(
        self,
        job_id: UUID,
        metadata: dict,
        *,
        owner: str | None = None,
        event_payload: dict | None = None,
    ) -> Job | None:
        """Suspend live work with its pause metadata and optional event atomically.

        A stale runner must not reopen a terminal job or pause another owner's
        run. The lease comparison also fences a claim racing the metadata read.
        Event sequence collisions retry the entire transaction, so neither the
        SUSPENDED row nor its human-input event can commit alone.

        Returns the updated Job, or ``None`` when the live/lease guard loses.
        """
        from langflow.services.jobs.api_key_authorization import preserve_api_key_job_authorization

        last_exc: Exception | None = None
        for attempt in range(_APPEND_EVENT_MAX_RETRIES):
            try:
                async with self._job_for_metadata_update(job_id) as (session, job):
                    if job is None:
                        return None
                    merged = preserve_api_key_job_authorization(job.job_metadata, metadata)
                    if job.status not in (JobStatus.QUEUED, JobStatus.IN_PROGRESS):
                        return None
                    prior = job.job_metadata or {}
                    if owner is not None and prior.get("owner") not in (None, owner):
                        return None
                    result = await session.exec(
                        update(Job)
                        .where(
                            Job.job_id == job_id,
                            col(Job.status).in_((JobStatus.QUEUED, JobStatus.IN_PROGRESS)),
                            _lease_guard((prior.get("owner"), prior.get("heartbeat_at"))),
                        )
                        .values(
                            status=JobStatus.SUSPENDED,
                            job_metadata=merged,
                        )
                        .execution_options(synchronize_session=False)
                    )
                    if result.rowcount != 1:
                        return None
                    if event_payload is not None:
                        current_max = (
                            await session.exec(select(func.max(JobEvent.seq)).where(JobEvent.job_id == job_id))
                        ).one()
                        session.add(
                            JobEvent(
                                job_id=job_id,
                                seq=(current_max or 0) + 1,
                                event_type=HUMAN_INPUT_REQUIRED_EVENT,
                                payload=dict(event_payload),
                            )
                        )
                    await session.flush()
                    await session.refresh(job)
                    return job
            except IntegrityError as exc:
                last_exc = exc
            except OperationalError as exc:
                if "lock" not in str(exc).lower() and "busy" not in str(exc).lower():
                    raise
                last_exc = exc
            await asyncio.sleep(min(0.05, 0.002 * (attempt + 1)))

        msg = f"suspend_job exhausted {_APPEND_EVENT_MAX_RETRIES} retries for job {job_id}"
        raise RuntimeError(msg) from last_exc

    async def set_result(self, job_id: UUID, result: dict | None) -> Job | None:
        """Persist the durable terminal result blob for a job.

        ``None`` clears a previously-written result (used when a late stop
        reconciles a racing completion to CANCELLED and the completed-run result
        must not linger on the terminal row).

        Returns the updated Job, or None if the row does not exist.
        """
        async with session_scope() as session:
            job = await session.get(Job, job_id)
            if job is None:
                return None
            job.result = result
            session.add(job)
            await session.flush()
            return job

    async def set_error(self, job_id: UUID, error: dict) -> Job | None:
        """Persist the durable terminal error blob for a job.

        Returns the updated Job, or None if the row does not exist.
        """
        async with session_scope() as session:
            job = await session.get(Job, job_id)
            if job is None:
                return None
            job.error = error
            session.add(job)
            await session.flush()
            return job

    async def set_live_result(self, job_id: UUID, result: dict | None, *, owner: str | None = None) -> bool:
        """Persist a runner result only while this owner still has live work."""
        return await self._set_live_payload(job_id, "result", result, owner=owner)

    async def set_live_error(self, job_id: UUID, error: dict, *, owner: str | None = None) -> bool:
        """Persist a runner error only while this owner still has live work."""
        return await self._set_live_payload(job_id, "error", error, owner=owner)

    async def _set_live_payload(
        self,
        job_id: UUID,
        field: Literal["result", "error"],
        value: dict | None,
        *,
        owner: str | None,
    ) -> bool:
        owner_expr = col(Job.job_metadata)["owner"].as_string()
        conditions = [Job.job_id == job_id, col(Job.status).in_((JobStatus.QUEUED, JobStatus.IN_PROGRESS))]
        if owner is not None:
            conditions.append(or_(owner_expr.is_(None), owner_expr == owner))
        async with session_scope() as session:
            result = await session.exec(update(Job).where(*conditions).values(**{field: value}))
            await session.flush()
            return result.rowcount == 1

    async def save_checkpoint(self, job_id: UUID, kind: str, blob: str) -> None:
        """Upsert the durable checkpoint blob for ``(job_id, kind)``.

        ``blob`` is already-serialized text persisted verbatim — the helper never
        parses it, so the graph producer (JSON) and the agent saver (base64 of
        msgpack, LE-1447) share one API. UNIQUE(job_id, kind) keeps a single live
        checkpoint per kind: a second save replaces the first.
        """
        # Why: a single-statement dialect upsert is atomic, so two concurrent savers (two vertices at
        # one pause boundary) never collide on UNIQUE(job_id, kind) — no read-then-insert race to log.
        now = datetime.now(timezone.utc)
        async with session_scope() as session:
            if session.get_bind().dialect.name == "postgresql":
                from sqlalchemy.dialects.postgresql import insert as _dialect_insert
            else:
                from sqlalchemy.dialects.sqlite import insert as _dialect_insert
            stmt = (
                _dialect_insert(JobCheckpoint)
                .values(id=uuid4(), job_id=job_id, kind=kind, blob=blob, created_at=now, updated_at=now)
                .on_conflict_do_update(index_elements=["job_id", "kind"], set_={"blob": blob, "updated_at": now})
            )
            await session.exec(stmt)

    async def load_checkpoint(self, job_id: UUID, kind: str) -> str | None:
        """Return the stored checkpoint blob for ``(job_id, kind)``, or None if absent."""
        async with session_scope() as session:
            stmt = select(JobCheckpoint).where(JobCheckpoint.job_id == job_id).where(JobCheckpoint.kind == kind)
            row = (await session.exec(stmt)).first()
            return row.blob if row is not None else None

    async def delete_checkpoint(self, job_id: UUID, kind: str) -> None:
        """Delete the checkpoint for ``(job_id, kind)``; no-op when none exists."""
        async with session_scope() as session:
            stmt = select(JobCheckpoint).where(JobCheckpoint.job_id == job_id).where(JobCheckpoint.kind == kind)
            row = (await session.exec(stmt)).first()
            if row is not None:
                await session.delete(row)
                await session.flush()

    async def get_pending_human_request(self, job_id: UUID) -> dict | None:
        async with session_scope() as session:
            stmt = (
                select(JobEvent)
                .where(JobEvent.job_id == job_id)
                .where(JobEvent.event_type == HUMAN_INPUT_REQUIRED_EVENT)
                .order_by(col(JobEvent.seq).desc())
            )
            row = (await session.exec(stmt)).first()
            return _unwrap_pause_payload(row.payload) if row is not None else None

    async def all_checkpoints(self, kind: str) -> list[tuple[UUID, str]]:
        """Return ``(job_id, blob)`` for every stored checkpoint of ``kind``.

        Lets a checkpoint store resolve the cross-row ABC lookups (by checkpoint
        id, run id, session id) it can't express through the job-keyed helper. The
        set is bounded: one row per actively-suspended job, dropped on completion.
        """
        async with session_scope() as session:
            stmt = select(JobCheckpoint).where(JobCheckpoint.kind == kind)
            rows = (await session.exec(stmt)).all()
            return [(row.job_id, row.blob) for row in rows]

    async def append_event(self, job_id: UUID, event_type: str, payload: dict) -> int:
        """Append a durable event for a job and return its per-job seq.

        Calls within the batching window share one transaction, including calls for
        different jobs. A cancelled window owner releases the lock so another caller
        can flush the queue. Once database work starts, its owner joins the shielded
        flush even on cancellation: another job's append must not be cancelled with
        it, and database work must never outlive all its callers.
        """
        lock = self._bind_append_lock()
        future: asyncio.Future[int] = asyncio.get_running_loop().create_future()
        item = _PendingAppend(job_id, event_type, payload, future)
        self._append_queue.append(item)
        try:
            async with lock:
                if not future.done():
                    # A bare sleep(0) doesn't wait in wall-clock time -- it only lets
                    # whatever's already scheduled on this tick run before we resume, so
                    # genuinely-simultaneous callers (e.g. a burst of concurrent requests)
                    # get a free chance to join. Only pay the real window -- a wait with
                    # nothing queued yet is a pure latency tax -- once that check finds
                    # someone actually waiting on us.
                    await asyncio.sleep(0)
                    if len(self._append_queue) > 1:
                        await asyncio.sleep(_APPEND_EVENT_BATCH_WINDOW_S)
                    batch, self._append_queue = self._append_queue, []
                    flush = asyncio.create_task(self._flush_append_batch(batch))
                    try:
                        await asyncio.shield(flush)
                    except asyncio.CancelledError:
                        # Shield alone would detach the flush. Join it before releasing
                        # the lock or propagating cancellation, including repeated cancels.
                        while not flush.done():
                            with contextlib.suppress(asyncio.CancelledError):
                                await asyncio.shield(flush)
                        flush.result()
                        raise
            return await future
        except asyncio.CancelledError:
            if future.done() and not future.cancelled():
                # A failed commit may have resolved our future while we joined the flush.
                # Retrieve its exception even though this caller propagates cancellation.
                future.exception()
            else:
                future.cancel()
            with contextlib.suppress(ValueError):
                self._append_queue.remove(item)
            raise

    async def _flush_append_batch(self, items: list[_PendingAppend]) -> None:
        """Commit a batch across jobs, retrying the transaction on seq collisions.

        UNIQUE(job_id, seq) guards per-job ordering against other processes. No
        caller receives a seq until session_scope has successfully committed it.
        """
        last_exc: Exception | None = None
        try:
            for attempt in range(_APPEND_EVENT_MAX_RETRIES):
                try:
                    async with session_scope() as session:
                        job_ids = {item.job_id for item in items}
                        stmt = (
                            select(JobEvent.job_id, func.max(JobEvent.seq))
                            .where(col(JobEvent.job_id).in_(job_ids))
                            .group_by(JobEvent.job_id)
                        )
                        result = await session.exec(stmt)
                        last_seqs = {job_id: max_seq or 0 for job_id, max_seq in result.all()}
                        events = []
                        seqs = []
                        for item in items:
                            next_seq = last_seqs.get(item.job_id, 0) + 1
                            last_seqs[item.job_id] = next_seq
                            seqs.append(next_seq)
                            events.append(
                                JobEvent(
                                    job_id=item.job_id,
                                    seq=next_seq,
                                    event_type=item.event_type,
                                    payload=item.payload,
                                )
                            )
                        session.add_all(events)
                        await session.flush()
                except IntegrityError as exc:
                    # Lost the (job_id, seq) race for this batch — re-read max and retry.
                    last_exc = exc
                except OperationalError as exc:
                    # SQLite "database is locked"/busy under concurrent writers is transient.
                    if "lock" not in str(exc).lower() and "busy" not in str(exc).lower():
                        raise
                    last_exc = exc
                else:
                    for item, seq in zip(items, seqs, strict=True):
                        if not item.future.done():
                            item.future.set_result(seq)
                    return
                # Yield + brief backoff so the contending writer can commit before we retry.
                await asyncio.sleep(min(0.05, 0.002 * (attempt + 1)))
            # Exhausted retries under sustained contention — surface the last collision.
            msg = f"append_event exhausted {_APPEND_EVENT_MAX_RETRIES} retries (seq contention)"
            raise RuntimeError(msg) from last_exc
        except asyncio.CancelledError:
            # Shutdown can cancel the flush itself, rather than its shielded owner.
            # Settle all callers before propagating that cancellation.
            for item in items:
                if not item.future.done():
                    item.future.cancel()
            raise
        except Exception as exc:  # noqa: BLE001 — every pending future must resolve, success or failure
            # Isolatable: the database (or the driver, before ever reaching it) cleanly
            # rejected the payload with no ambiguity about what was committed -- safe to
            # split and retry per job. DataError (e.g. a NUL byte in JSONB) is one such
            # case: Postgres rejects it synchronously, pre-commit, same as a client-side
            # StatementError. Anything else under DBAPIError (OperationalError and the
            # like) may reflect a connection drop mid-commit -- genuinely ambiguous about
            # what landed -- so those still poison the whole batch rather than replay it.
            isolatable = (isinstance(exc, StatementError) and not isinstance(exc, DBAPIError)) or isinstance(
                exc, DataError
            )
            if isolatable:
                by_job: dict[UUID, list[_PendingAppend]] = {}
                for item in items:
                    by_job.setdefault(item.job_id, []).append(item)
                if len(by_job) > 1:
                    for job_items in by_job.values():
                        await self._flush_append_batch(job_items)
                    return
            for item in items:
                if not item.future.done():
                    item.future.set_exception(exc)

    async def read_events(self, job_id: UUID, after_seq: int = 0) -> list[JobEvent]:
        """Return durable events for a job with seq > after_seq, ordered by seq.

        ``after_seq`` is the SSE Last-Event-ID cursor; pass 0 to read from the
        start.
        """
        async with session_scope() as session:
            stmt = (
                select(JobEvent)
                .where(JobEvent.job_id == job_id)
                .where(JobEvent.seq > after_seq)
                .order_by(col(JobEvent.seq).asc())
            )
            result = await session.exec(stmt)
            return list(result.all())

    async def write_signal(self, job_id: UUID, signal_type: SignalType, data: dict | None = None) -> ExecutionSignal:
        """Write a control signal for a job (e.g. STOP).

        The runner consumes it at the next vertex boundary and stamps
        ``consumed_at``.
        """
        async with session_scope() as session:
            signal = ExecutionSignal(job_id=job_id, signal_type=signal_type, data=data)
            session.add(signal)
            await session.flush()
            await session.refresh(signal)
            return signal

    async def unconsumed_signals(self, job_id: UUID) -> list[ExecutionSignal]:
        """Return signals for a job that have not yet been consumed, oldest first."""
        async with session_scope() as session:
            stmt = (
                select(ExecutionSignal)
                .where(ExecutionSignal.job_id == job_id)
                .where(col(ExecutionSignal.consumed_at).is_(None))
                .order_by(col(ExecutionSignal.created_at).asc())
            )
            result = await session.exec(stmt)
            return list(result.all())

    async def consume_signals(self, job_id: UUID, signal_type: SignalType) -> int:
        """Stamp ``consumed_at`` on a job's unconsumed signals of ``signal_type``.

        The runner calls this once it has acted on a STOP so the signal does not
        linger: ``unconsumed_signals`` filters on ``consumed_at IS NULL``, so an
        unstamped STOP would (a) grow the table forever and (b) make a later
        re-enqueued run of the same job self-cancel off the stale signal. Returns
        the number of rows stamped.
        """
        now = datetime.now(timezone.utc)
        async with session_scope() as session:
            stmt = (
                select(ExecutionSignal)
                .where(ExecutionSignal.job_id == job_id)
                .where(ExecutionSignal.signal_type == signal_type)
                .where(col(ExecutionSignal.consumed_at).is_(None))
            )
            result = await session.exec(stmt)
            rows = list(result.all())
            for row in rows:
                row.consumed_at = now
                session.add(row)
            await session.flush()
            return len(rows)

    async def cancel_job_for_stop(self, job_id: UUID, *, owner: str | None = None) -> bool:
        """Cancel this owner's job and consume its pending STOP atomically.

        A late STOP may supersede completion, but never another owner's lease.
        Comparing the observed lease in the UPDATE closes the read-to-write
        race, and consuming the signal in the same transaction means a stale
        runner cannot take the new owner's stop away.
        """
        pending_stop = (
            select(ExecutionSignal.id)
            .where(
                ExecutionSignal.job_id == job_id,
                ExecutionSignal.signal_type == SignalType.STOP,
                col(ExecutionSignal.consumed_at).is_(None),
            )
            .exists()
        )
        async with session_scope() as session:
            job = await session.get(Job, job_id)
            if job is None:
                return False
            prior = job.job_metadata or {}
            if owner is not None and prior.get("owner") not in (None, owner):
                return False
            now = datetime.now(timezone.utc)
            cancelled = await session.exec(
                update(Job)
                .where(
                    Job.job_id == job_id,
                    _lease_guard((prior.get("owner"), prior.get("heartbeat_at"))),
                    pending_stop,
                )
                .values(status=JobStatus.CANCELLED, finished_timestamp=now)
                .execution_options(synchronize_session=False)
            )
            if cancelled.rowcount != 1:
                return False
            consumed = await session.exec(
                update(ExecutionSignal)
                .where(
                    ExecutionSignal.job_id == job_id,
                    ExecutionSignal.signal_type == SignalType.STOP,
                    col(ExecutionSignal.consumed_at).is_(None),
                )
                .values(consumed_at=now)
            )
            if consumed.rowcount == 0:
                # Another stopper can consume the signal while our UPDATE waits
                # for its job-row lock. It owns the cancellation and finalization.
                await session.rollback()
                return False
            await session.flush()
            return True

    async def heartbeat(self, job_id: UUID, owner: str) -> bool:
        """Renew this owner's live lease, returning False if it was lost.

        This is the liveness signal a reconciler reads to tell a live in-flight
        run from a genuinely orphaned one: only the running owner refreshes it,
        and a reconciler only fails/requeues a job whose heartbeat is STALE
        (``is_lease_stale``).

        Written to BOTH ``job_metadata["heartbeat_at"]`` (the claim token the
        guarded release/terminalize paths compare exactly) and the typed
        ``lease_heartbeat_at`` column (what the claim poll can filter on in SQL),
        in ONE write so the two can never disagree about whether this lease is
        live. The metadata side is a shallow merge, so persisted request / retry
        flags are preserved.
        """
        now = datetime.now(timezone.utc)
        async with self._job_for_metadata_update(job_id) as (session, job):
            if job is None or job.status not in (JobStatus.QUEUED, JobStatus.IN_PROGRESS):
                return False
            prior = job.job_metadata or {}
            if prior.get("owner") not in (None, owner):
                return False
            result = await session.exec(
                update(Job)
                .where(
                    Job.job_id == job_id,
                    col(Job.status).in_((JobStatus.QUEUED, JobStatus.IN_PROGRESS)),
                    _lease_guard((prior.get("owner"), prior.get("heartbeat_at"))),
                )
                .values(
                    job_metadata={**prior, "owner": owner, "heartbeat_at": now.isoformat()},
                    lease_heartbeat_at=now,
                )
            )
            await session.flush()
            return result.rowcount == 1

    @staticmethod
    def is_lease_stale(job: Job, *, lease_ttl_s: float) -> bool:
        """True when a job's heartbeat is older than ``lease_ttl_s`` (or absent).

        An absent heartbeat means the owner never recorded liveness (it died in
        the QUEUED->IN_PROGRESS window, or this is a legacy row), so it is
        treated as stale and reconcilable. A fresh heartbeat (within the TTL)
        means a live owner is running the job and a reconciler must NOT touch it.
        """
        meta = job.job_metadata or {}
        raw = meta.get("heartbeat_at")
        if not raw:
            return True
        try:
            hb = datetime.fromisoformat(raw)
        except (TypeError, ValueError):
            return True
        if hb.tzinfo is None:
            hb = hb.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - hb).total_seconds()
        return age > lease_ttl_s

    def _heartbeat_stamp(self) -> dict[str, str]:
        return {"owner": self._owner, "heartbeat_at": datetime.now(timezone.utc).isoformat()}

    async def start_keep_alive(self, job_id: UUID, *, interval_s: float | None = None, beat_now: bool = True) -> None:
        """Heartbeat ``job_id`` from this process for as long as it stays IN_PROGRESS.

        For runs that execute in this process outside the background runner, which
        heartbeats its own jobs. A job with no heartbeat looks orphaned to the first
        sweep that runs while it is in flight (a sibling worker's startup sweep, or
        the Redis-fallback watchdog), which fails it as worker_lost. The heartbeat
        ends at ``stop_keep_alive`` or once the job leaves IN_PROGRESS.

        Each heartbeat rewrites ``job_metadata`` whole, so the caller must not write
        that column itself until ``stop_keep_alive`` returns.

        ``beat_now=False`` waits one interval before the first heartbeat. Only for a
        job inserted heartbeated (``create_job(heartbeat=True)``) moments ago: its
        heartbeat is still fresh, and a run shorter than the interval writes none.
        """
        if job_id in self._keep_alives:
            return
        if interval_s is None:
            from langflow.services.deps import get_settings_service

            interval_s = get_settings_service().settings.background_heartbeat_interval_s
        stop = asyncio.Event()
        loop = self._keep_alive_loop(job_id, stop, max(interval_s, _MIN_HEARTBEAT_INTERVAL_S), beat_now=beat_now)
        task = asyncio.create_task(loop)
        self._keep_alives[job_id] = (task, stop)
        task.add_done_callback(lambda done: self._forget_keep_alive(job_id, done))

    def is_kept_alive_here(self, job_id: UUID) -> bool:
        """True while this process heartbeats ``job_id``, so its owner is alive whatever the heartbeat's age."""
        return job_id in self._keep_alives

    async def stop_keep_alive(self, job_id: UUID) -> None:
        """Stop ``job_id``'s heartbeat, returning only once no heartbeat write is in flight."""
        entry = self._keep_alives.pop(job_id, None)
        if entry is None:
            return
        task, stop = entry
        stop.set()
        await asyncio.wait({task})

    async def _keep_alive_loop(self, job_id: UUID, stop: asyncio.Event, interval_s: float, *, beat_now: bool) -> None:
        if not beat_now:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=interval_s)
        while not stop.is_set() and await self._beat(job_id):
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=interval_s)

    async def _beat(self, job_id: UUID) -> bool:
        """Heartbeat ``job_id`` if it is still IN_PROGRESS. False once it is not."""
        # A transient DB error must not end the heartbeat (the suppress). The beat runs on a
        # DEDICATED pool (session_scope_for_heartbeat), not the shared application pool: a run
        # whose pool is saturated by concurrent requests must still record liveness, or
        # sweep_orphans reaps it as worker_lost though it is alive and finishing (LE-3302 F-03).
        with contextlib.suppress(Exception):
            async with self._job_for_metadata_update(job_id, heartbeat_pool=True) as (session, job):
                if job is None or job.status != JobStatus.IN_PROGRESS:
                    return False
                job.job_metadata = {**(job.job_metadata or {}), **self._heartbeat_stamp()}
                session.add(job)
                await session.flush()
        return True

    def _forget_keep_alive(self, job_id: UUID, task: asyncio.Task) -> None:
        if not task.cancelled():
            task.exception()  # Retrieve it, so a crashed loop is not reported as never retrieved.
        entry = self._keep_alives.get(job_id)
        if entry is not None and entry[0] is task:
            del self._keep_alives[job_id]

    async def increment_attempt_if(self, job_id: UUID, *, expected: int, new: int) -> bool:
        """Atomically bump ``job_metadata.attempt`` from ``expected`` to ``new``.

        Returns True only for the single caller whose read-modify-write observed
        ``attempt == expected`` and committed. Concurrent reconcilers reading the
        same ``expected`` race on the row, but UNIQUE row identity + a re-read
        under the write lock means only one transaction's conditional UPDATE
        matches: every other sees ``rowcount == 0`` and returns False. This
        closes the lost-update window where two reconcilers both bumped 1->2 and
        each requeued, pushing a job past ``max_attempts``.

        Portable across SQLite and Postgres: the conditional UPDATE matches the
        JSON-extracted attempt cast to integer, the same single-row-conditional
        primitive every other single-flight guard here relies on.
        """
        from sqlalchemy import Integer
        from sqlalchemy import cast as sa_cast
        from sqlmodel import update

        attempt_expr = sa_cast(col(Job.job_metadata)["attempt"].as_string(), Integer)
        async with self._job_for_metadata_update(job_id) as (session, job):
            if job is None:
                return False
            merged = {**(job.job_metadata or {}), "attempt": new}
            stmt = update(Job).where(Job.job_id == job_id, attempt_expr == expected).values(job_metadata=merged)
            result = await session.exec(stmt)  # type: ignore[call-overload]
            await session.flush()
            return result.rowcount == 1

    async def retry_requeue_claim(
        self,
        job_id: UUID,
        *,
        expected_attempt: int,
        expected_lease: tuple[str | None, str | None] | None = None,
    ) -> bool:
        """Atomically bump ``attempt`` AND flip IN_PROGRESS->QUEUED for a retry requeue.

        A SINGLE conditional UPDATE guarded by BOTH ``attempt == expected_attempt``
        AND ``status == IN_PROGRESS``. The winner sets ``attempt = expected+1`` and
        ``status = QUEUED`` in one statement; every racing reconciler then sees
        either a changed attempt or a non-IN_PROGRESS status and gets
        ``rowcount == 0``. This closes the window that a separate increment +
        ``update_job_status(QUEUED)`` left open, where a second reconciler could
        read the already-bumped attempt on a still-IN_PROGRESS row and bump it
        again past ``max_attempts``. Portable across SQLite and Postgres.
        """
        from sqlalchemy import Integer
        from sqlalchemy import cast as sa_cast
        from sqlmodel import update

        attempt_expr = sa_cast(col(Job.job_metadata)["attempt"].as_string(), Integer)
        async with self._job_for_metadata_update(job_id) as (session, job):
            if job is None:
                return False
            # The dead worker's owner/heartbeat_at are deliberately kept: the next
            # claimant's staleness check overwrites both, and dropping them here
            # would widen this UPDATE beyond the attempt CAS. Do not key off
            # ``owner`` on a QUEUED row — it can name a dead worker.
            merged = {**(job.job_metadata or {}), "attempt": expected_attempt + 1}
            conditions = [Job.job_id == job_id, attempt_expr == expected_attempt, Job.status == JobStatus.IN_PROGRESS]
            if expected_lease is not None:
                conditions.append(_lease_guard(expected_lease))
            stmt = update(Job).where(*conditions).values(job_metadata=merged, status=JobStatus.QUEUED)
            result = await session.exec(stmt)  # type: ignore[call-overload]
            await session.flush()
            return result.rowcount == 1

    async def claim_queued_lease(
        self,
        job_id: UUID,
        *,
        owner: str,
        lease_ttl_s: float,
        heartbeat_at: str | None = None,
    ) -> bool:
        """Lease-claim a QUEUED row WITHOUT flipping its status. Returns True if won.

        Single-flight ownership for the claim/re-enqueue path that deliberately
        does NOT move the row to IN_PROGRESS. Keeping the
        row QUEUED means a re-enqueue that crashes before the runner emits its
        first transition leaves the job re-runnable (the sweep never fails QUEUED
        rows, and the next boot re-claims it once this lease goes stale) instead
        of becoming a stranded IN_PROGRESS that gets failed worker_lost. The
        runner's ``execute_with_status`` performs the real QUEUED->IN_PROGRESS
        flip when it actually starts.

        The claim succeeds only when the row is QUEUED and its current lease is
        absent or stale, and the conditional UPDATE matches the EXACT prior
        ``heartbeat_at`` we read, so two workers racing the same stale row see
        only one ``rowcount == 1``. A caller-supplied ``heartbeat_at`` becomes
        the claim token for a later guarded release or terminalization. Portable
        across SQLite and Postgres.
        """
        from sqlmodel import update

        hb_expr = col(Job.job_metadata)["heartbeat_at"].as_string()
        # The lease starts now whether or not the caller supplied its own token.
        claim_now = datetime.now(timezone.utc)
        claim_heartbeat = heartbeat_at or claim_now.isoformat()
        async with self._job_for_metadata_update(job_id) as (session, job):
            if job is None or job.status != JobStatus.QUEUED:
                return False
            meta = job.job_metadata or {}
            prior_hb = meta.get("heartbeat_at")
            # A fresh lease means another worker already owns this claim window.
            if not self.is_lease_stale(job, lease_ttl_s=lease_ttl_s):
                return False
            merged = {**meta, "owner": owner, "heartbeat_at": claim_heartbeat}
            # Guard on the exact prior heartbeat so a concurrent claimer that
            # already stamped its own loses the conditional UPDATE.
            guard = hb_expr.is_(None) if prior_hb is None else hb_expr == prior_hb
            stmt = (
                update(Job)
                .where(Job.job_id == job_id, Job.status == JobStatus.QUEUED, guard)
                .values(job_metadata=merged, lease_heartbeat_at=claim_now)
            )
            result = await session.exec(stmt)  # type: ignore[call-overload]
            await session.flush()
            return result.rowcount == 1

    async def in_progress_workflow_job_ids(self) -> list[UUID]:
        """Return the ids of every IN_PROGRESS workflow job (for the watchdog)."""
        async with session_scope() as session:
            stmt = select(Job.job_id).where(
                Job.status == JobStatus.IN_PROGRESS,
                Job.type == JobType.WORKFLOW,
            )
            result = await session.exec(stmt)
            return list(result.all())

    async def claim_next_queued_lease(self, *, owner: str, lease_ttl_s: float, candidates: int = 5) -> UUID | None:
        """Lease-claim the oldest claimable QUEUED workflow job. Returns its id, or None.

        The claim itself is ``claim_queued_lease`` — the exact-heartbeat
        conditional UPDATE that already guarantees single-flight on SQLite and
        Postgres — so this only adds the FIFO pick: read the oldest QUEUED
        workflow ids and take the first one whose lease claim wins. A lost race
        on one candidate falls through to the next, so N workers polling
        concurrently spread across N distinct jobs instead of all retrying the
        head of the queue.

        The candidate window EXCLUDES rows whose lease is still fresh. Those
        belong to a worker that just claimed them and is about to start, so
        ``claim_queued_lease`` would reject every one of them anyway. Filtering
        them out in SQL instead of discovering it per row is what keeps the
        window useful: it is read once per poll and never re-read, so a worker
        that keeps re-leasing rows it cannot run (one whose secret key does not
        match the API's, for instance) would otherwise fill every slot with rows
        no one can claim and starve the whole fleet, however deep the queue is.

        A fresh lease on a QUEUED row only ever lasts ``lease_ttl_s``, so a row
        hidden here is never hidden for long, and a crashed claimant's row
        reappears on its own.
        """
        # ponytail: plain SELECT + per-row conditional claim; add FOR UPDATE
        # SKIP LOCKED on postgres if claim contention ever measurably matters.
        from sqlalchemy import or_

        lease_cutoff = datetime.now(timezone.utc) - timedelta(seconds=lease_ttl_s)
        async with session_scope() as session:
            stmt = (
                select(Job.job_id)
                .where(
                    Job.status == JobStatus.QUEUED,
                    Job.type == JobType.WORKFLOW,
                    # NULL covers legacy rows and any lease cleared on release.
                    or_(
                        col(Job.lease_heartbeat_at).is_(None),
                        col(Job.lease_heartbeat_at) <= lease_cutoff,
                    ),
                )
                .order_by(col(Job.created_timestamp).asc())
                .limit(candidates)
            )
            result = await session.exec(stmt)
            candidate_ids = list(result.all())
        for job_id in candidate_ids:
            if await self.claim_queued_lease(job_id, owner=owner, lease_ttl_s=lease_ttl_s):
                return job_id
        return None

    async def fail_in_progress_job(
        self, job_id: UUID, *, error: dict, expected_lease: tuple[str | None, str | None] | None = None
    ) -> bool:
        """Atomically flip an IN_PROGRESS job to FAILED with its error blob. Returns True if we won.

        Single-flight guard for the worker_lost reconcile: a conditional
        ``UPDATE job SET status=FAILED WHERE job_id=? AND status='IN_PROGRESS'``
        means only ONE racer's update affects the row (``rowcount == 1``); every
        other concurrent watchdog sees ``rowcount == 0`` and must not append its
        own terminal event. The error blob rides the SAME UPDATE, so no reader
        can ever observe a FAILED row without its error, and a watchdog crash
        right after the flip cannot leave the blob missing forever. Works
        identically on SQLite and Postgres (a single-row conditional UPDATE is
        atomic on both), so N workers' periodic watchdogs scanning the same
        orphan cannot each append a duplicate ``run_failed`` milestone.
        """
        from sqlmodel import update

        conditions = [Job.job_id == job_id, Job.status == JobStatus.IN_PROGRESS]
        if expected_lease is not None:
            conditions.append(_lease_guard(expected_lease))
        async with session_scope() as session:
            stmt = (
                update(Job)
                .where(*conditions)
                .values(status=JobStatus.FAILED, error=dict(error), finished_timestamp=datetime.now(timezone.utc))
            )
            result = await session.exec(stmt)  # type: ignore[call-overload]
            await session.flush()
            return result.rowcount == 1

    async def begin_live_job(self, job_id: UUID, *, owner: str | None = None) -> bool:
        """Flip a still-live job to IN_PROGRESS. Returns True if we won.

        Guarded on the row not already being terminal, NOT on it being QUEUED. A
        resume legitimately re-enters a SUSPENDED row, which is live work waiting on
        a human rather than a finished verdict, so a QUEUED-only guard rejects every
        resumed run. What must never happen is a late starter dragging a row that
        already COMPLETED or FAILED back to IN_PROGRESS, which re-arms every terminal
        write below it.

        Shares ``terminalize_live_job``'s owner predicate, including letting an absent
        owner through: a requeued row can still name the worker that lost it.
        """
        from sqlalchemy import or_
        from sqlmodel import update

        owner_expr = col(Job.job_metadata)["owner"].as_string()
        conditions = [Job.job_id == job_id, col(Job.status).not_in(_RETAINABLE_STATUSES)]
        if owner is not None:
            conditions.append(or_(owner_expr.is_(None), owner_expr == owner))
        async with session_scope() as session:
            result = await session.exec(
                update(Job).where(*conditions).values(status=JobStatus.IN_PROGRESS)  # type: ignore[call-overload]
            )
            await session.flush()
            return result.rowcount == 1

    async def terminalize_live_job(
        self, job_id: UUID, status: JobStatus, *, owner: str | None = None, error: dict | None = None
    ) -> bool:
        """Atomically flip a still-live job to COMPLETED. Returns True if we won.

        The success write used to be unconditional while the watchdog's failure
        write was guarded, so the two could not both be right. A run whose
        heartbeat stalled long enough to be reconciled as worker_lost would
        finish and flip the row back from FAILED to COMPLETED, leaving a
        completed job that still carries a ``run_failed`` event after a
        reattached client had already been told it failed.

        Guarded on the row not already being terminal rather than on
        IN_PROGRESS, because callers that pass ``mark_in_progress=False`` own the
        status themselves and must not be stranded non-terminal by a guard that
        does not match what they wrote.

        ``owner`` closes the retry case: once a requeued job has been claimed by
        somebody else, the original run must not complete a row a different
        worker now owns. Callers outside the fleet pass None and get the status
        guard alone, which is all a single-runner path can race against.

        ``error`` is written in the same conditional update when supplied, so a
        stale runner cannot replace another worker's error or terminal verdict.

        An absent owner passes the guard, because the owner is written by the
        heartbeat rather than at claim time: a run short enough to finish before
        its first beat has nobody's name on its row, and must still be allowed to
        complete. The guard is "not somebody else's", not "provably mine".
        """
        from sqlalchemy import or_
        from sqlmodel import update

        owner_expr = col(Job.job_metadata)["owner"].as_string()
        conditions = [Job.job_id == job_id, col(Job.status).not_in(_RETAINABLE_STATUSES)]
        if owner is not None:
            conditions.append(or_(owner_expr.is_(None), owner_expr == owner))
        async with session_scope() as session:
            stmt = update(Job).where(*conditions).values(status=status, finished_timestamp=datetime.now(timezone.utc))
            if error is not None:
                stmt = stmt.values(error=dict(error))
            result = await session.exec(stmt)  # type: ignore[call-overload]
            await session.flush()
            return result.rowcount == 1

    async def _terminalize_or_log(self, job_id: UUID, status: JobStatus, *, owner: str | None) -> None:
        """Write a terminal status if the row is still ours, and say so when it is not.

        Losing here means something terminal landed under us, almost always a watchdog
        reconciling this run after its heartbeat stalled. The durable row keeps the
        verdict that was already reported to any reattached client, and this is logged
        rather than swallowed because the race firing is worth seeing.
        """
        from lfx.log import logger

        if not await self.terminalize_live_job(job_id, status, owner=owner):
            await logger.awarning(
                f"Job {job_id} ended {status.value} but its row was no longer live; "
                "leaving the terminal status already written"
            )

    async def complete_live_job(self, job_id: UUID, *, owner: str | None = None) -> bool:
        """Terminalize as COMPLETED. Thin alias kept for the success path's readability."""
        return await self.terminalize_live_job(job_id, JobStatus.COMPLETED, owner=owner)

    async def release_queued_lease(self, job_id: UUID, *, owner: str, heartbeat_at: str) -> bool:
        """Release this owner's QUEUED lease without clearing a newer claim.

        The status, owner, and exact heartbeat guards make the whole-metadata
        replacement safe across SQLite and Postgres: a worker that has replaced
        or refreshed this lease cannot have its claim erased by a stale recovery.
        """
        from sqlmodel import update

        owner_expr = col(Job.job_metadata)["owner"].as_string()
        hb_expr = col(Job.job_metadata)["heartbeat_at"].as_string()
        async with self._job_for_metadata_update(job_id) as (session, job):
            if job is None or job.status != JobStatus.QUEUED:
                return False
            metadata = dict(job.job_metadata or {})
            if metadata.get("owner") != owner or metadata.get("heartbeat_at") != heartbeat_at:
                return False
            metadata.pop("owner", None)
            metadata.pop("heartbeat_at", None)
            stmt = (
                update(Job)
                .where(
                    Job.job_id == job_id,
                    Job.status == JobStatus.QUEUED,
                    owner_expr == owner,
                    hb_expr == heartbeat_at,
                )
                .values(job_metadata=metadata or None, lease_heartbeat_at=None)
            )
            result = await session.exec(stmt)  # type: ignore[call-overload]
            await session.flush()
            return result.rowcount == 1

    async def fail_queued_job(
        self,
        job_id: UUID,
        *,
        owner: str,
        heartbeat_at: str,
        error: dict,
        event_type: str,
    ) -> bool:
        """Atomically terminalize this owner's QUEUED claim with its durable event.

        The entire status-CAS + event transaction is retried after a per-job
        sequence collision or transient SQLite writer lock. Rolling back before
        each retry leaves the job QUEUED under the exact original lease, so a
        retry either commits both records or safely loses to a newer claim.
        """
        from sqlmodel import update

        owner_expr = col(Job.job_metadata)["owner"].as_string()
        hb_expr = col(Job.job_metadata)["heartbeat_at"].as_string()
        last_exc: Exception | None = None
        for attempt in range(_APPEND_EVENT_MAX_RETRIES):
            try:
                async with session_scope() as session:
                    job = await session.get(Job, job_id)
                    if job is None or job.status != JobStatus.QUEUED:
                        return False
                    metadata = job.job_metadata or {}
                    if metadata.get("owner") != owner or metadata.get("heartbeat_at") != heartbeat_at:
                        return False
                    stmt = (
                        update(Job)
                        .where(
                            Job.job_id == job_id,
                            Job.status == JobStatus.QUEUED,
                            owner_expr == owner,
                            hb_expr == heartbeat_at,
                        )
                        .values(
                            status=JobStatus.FAILED,
                            error=dict(error),
                            finished_timestamp=datetime.now(timezone.utc),
                        )
                    )
                    result = await session.exec(stmt)  # type: ignore[call-overload]
                    if result.rowcount != 1:
                        return False
                    current_max = (
                        await session.exec(select(func.max(JobEvent.seq)).where(JobEvent.job_id == job_id))
                    ).one()
                    session.add(
                        JobEvent(
                            job_id=job_id,
                            seq=(current_max or 0) + 1,
                            event_type=event_type,
                            payload=dict(error),
                        )
                    )
                    await session.flush()
                    return True
            except IntegrityError as exc:
                last_exc = exc
            except OperationalError as exc:
                if "lock" not in str(exc).lower() and "busy" not in str(exc).lower():
                    raise
                last_exc = exc
            await asyncio.sleep(min(0.05, 0.002 * (attempt + 1)))

        msg = f"fail_queued_job exhausted {_APPEND_EVENT_MAX_RETRIES} retries for job {job_id} (event seq contention)"
        raise RuntimeError(msg) from last_exc

    async def publish_suspended_resume(
        self, job_id: UUID, *, request_id: str, decision: Any, enqueue: bool = False, owner: str | None = None
    ) -> UUID | None:
        """Commit a decision with its queued job or local lease. Return the winning signal ID.

        A scaled API must not claim a lease that would strand the job on exit.
        Local dispatch must skip the queue even when the executor has no owner.
        """
        async with self._job_for_metadata_update(job_id) as (session, job):
            if job is None or job.type != JobType.WORKFLOW or job.status != JobStatus.SUSPENDED:
                return None
            metadata = dict(job.job_metadata or {})
            # The job can pause again between the facade's read and this lock.
            pending = metadata.get("pending_request_id")
            if pending is not None and pending != request_id:
                return None
            now = datetime.now(timezone.utc)
            if enqueue or owner is None:
                metadata.pop("owner", None)
                metadata.pop("heartbeat_at", None)
            else:
                metadata.update(owner=owner, heartbeat_at=now.isoformat())
            stmt = (
                update(Job)
                .where(col(Job.job_id) == job_id, col(Job.status) == JobStatus.SUSPENDED)
                .values(
                    status=JobStatus.QUEUED if enqueue else JobStatus.IN_PROGRESS,
                    job_metadata=metadata or None,
                    lease_heartbeat_at=None if enqueue or owner is None else now,
                )
            )
            result = await session.exec(stmt)
            if result.rowcount != 1:
                return None
            # A failed dispatch on an older version could leave an unread
            # decision. The runner reads the oldest one first. Preserve STOP.
            await session.exec(
                update(ExecutionSignal)
                .where(
                    col(ExecutionSignal.job_id) == job_id,
                    col(ExecutionSignal.signal_type) == SignalType.RESUME,
                    col(ExecutionSignal.consumed_at).is_(None),
                )
                .values(consumed_at=now)
            )
            signal = ExecutionSignal(
                job_id=job_id, signal_type=SignalType.RESUME, data={"request_id": request_id, "decision": decision}
            )
            session.add(signal)
            await session.flush()
            return signal.id

    async def rollback_local_resume(self, job_id: UUID, *, owner: str | None, signal_id: UUID) -> bool:
        """Undo a failed submission only while its own decision is still pending."""
        async with self._job_for_metadata_update(job_id) as (session, job):
            if job is None or job.status != JobStatus.IN_PROGRESS:
                return False
            metadata = dict(job.job_metadata or {})
            if metadata.get("owner") != owner:
                return False
            result = await session.exec(
                update(ExecutionSignal)
                .where(
                    col(ExecutionSignal.id) == signal_id,
                    col(ExecutionSignal.job_id) == job_id,
                    col(ExecutionSignal.signal_type) == SignalType.RESUME,
                    col(ExecutionSignal.consumed_at).is_(None),
                )
                .values(consumed_at=datetime.now(timezone.utc))
            )
            if result.rowcount != 1:
                return False
            metadata.pop("owner", None)
            metadata.pop("heartbeat_at", None)
            job.job_metadata = metadata or None
            job.status = JobStatus.SUSPENDED
            job.lease_heartbeat_at = None
            await session.flush()
            return True

    async def purge_terminal_jobs(self, *, older_than_days: float, limit: int = 5000) -> int:
        """Delete terminal jobs older than the window plus their child rows. Returns rows deleted.

        Retention for the durable job store: every flow run writes a job row
        (v1 runs and builds, v2 workflow runs, ingestion, trigger firings) and
        nothing else deletes it, while ``job_events`` grows a row per durable
        milestone of a background run. Only terminal runs are eligible (see
        ``_RETAINABLE_STATUSES``); live work is never purged at any age.

        The child tables (``job_events``, ``execution_signals``,
        ``job_checkpoints``) carry ``job_id`` as a plain indexed column with NO
        foreign key, so nothing cascades: they are deleted explicitly here, or
        they survive as orphans no query can reach again.

        Age comes from the terminal timestamp, falling back to creation for a
        row that reached a terminal status without one. Deletes are chunked by
        ``limit`` so a pass never takes a long lock or bloats one transaction;
        a caller with a backlog loops until a pass returns fewer than ``limit``.

        Every API worker runs the sweep, so concurrent callers are expected. On
        Postgres the batch is selected ``FOR UPDATE SKIP LOCKED``: a second
        sweep skips rows the first has locked and takes a disjoint batch instead
        of queueing behind it (or deadlocking on the child deletes), and a
        selected row cannot change status before it is deleted. SQLite renders
        no lock clause, so a metrics-archive insert reserves its writer before
        selecting the batch. Background outcome totals are archived in this
        same transaction, independently of whether Prometheus is enabled.

        On SQLite, each DELETE uses at most 500 job IDs to stay below older
        builds' 999-variable limit; the selected batch remains one transaction.

        Ingestion jobs referenced by memory workflow runs are retained while
        those references exist: their ON DELETE SET NULL foreign key would
        otherwise make already-ingested runs count as pending again.

        A job a trigger ledger row still marks DISPATCHED is skipped until the
        dispatcher records its outcome: ``reconcile_dispatched`` reads that
        outcome by joining the job, so purging the job first would leave the
        ledger row DISPATCHED forever. A later sweep purges it once reconciled.

        Both arguments must be positive. A zero window makes every terminal job
        eligible and a negative one dates the cutoff in the future, and SQLite
        reads a negative ``LIMIT`` as unbounded, so either would turn a
        retention pass into a wholesale delete. The sweep never passes them
        (retention is off at 0), but this method is public, so it guards itself.
        """
        if older_than_days <= 0:
            msg = f"older_than_days must be positive, got {older_than_days!r}"
            raise ValueError(msg)
        if limit <= 0:
            msg = f"limit must be positive, got {limit!r}"
            raise ValueError(msg)

        from sqlalchemy import exists
        from sqlmodel import delete

        from langflow.services.database.models.memory_base.model import MemoryBaseWorkflowRun
        from langflow.services.database.models.trigger.model import TriggerEvent
        from langflow.services.database.models.trigger.schemas import TriggerEventState

        cutoff = datetime.now(timezone.utc) - timedelta(days=older_than_days)
        aged_at = func.coalesce(col(Job.finished_timestamp), col(Job.created_timestamp))
        awaiting_reconcile = exists().where(
            col(TriggerEvent.job_id) == col(Job.job_id),
            col(TriggerEvent.state) == TriggerEventState.DISPATCHED.value,
        )
        preserves_memory_state = exists().where(col(MemoryBaseWorkflowRun.ingestion_job_id) == col(Job.job_id))
        async with session_scope() as session:
            await prepare_retention_metrics(session)
            result = await session.exec(
                select(Job.job_id)
                .where(
                    col(Job.status).in_(_RETAINABLE_STATUSES),
                    aged_at < cutoff,
                    ~awaiting_reconcile,
                    ~preserves_memory_state,
                )
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
            job_ids = list(result.all())
            if not job_ids:
                return 0
            delete_batch_size = 500 if session.get_bind().dialect.name == "sqlite" else len(job_ids)
            for start in range(0, len(job_ids), delete_batch_size):
                batch_ids = job_ids[start : start + delete_batch_size]
                await archive_retention_metrics(session, batch_ids)
                for child in (JobEvent, ExecutionSignal, JobCheckpoint):
                    await session.exec(delete(child).where(col(child.job_id).in_(batch_ids)))  # type: ignore[call-overload]
                await session.exec(delete(Job).where(col(Job.job_id).in_(batch_ids)))  # type: ignore[call-overload]
            await session.flush()
            return len(job_ids)

    async def claim_suspended_for_resume(self, job_id: UUID, *, owner: str | None = None) -> bool:
        """Atomically flip SUSPENDED->IN_PROGRESS for resume; True iff this caller won.

        The single conditional ``UPDATE ... WHERE status = SUSPENDED`` is the single-use
        primitive: only one concurrent resume gets ``rowcount == 1``. Going straight to
        IN_PROGRESS (with a fresh heartbeat) means a racing startup sweep sees a non-QUEUED,
        live row and cannot double-enqueue it.
        """
        from sqlmodel import update

        now = datetime.now(timezone.utc).isoformat()
        async with self._job_for_metadata_update(job_id) as (session, job):
            if job is None:
                return False
            merged = {**(job.job_metadata or {})}
            if owner is not None:
                merged.update({"owner": owner, "heartbeat_at": now})
            stmt = (
                update(Job)
                .where(Job.job_id == job_id, Job.status == JobStatus.SUSPENDED)
                .values(status=JobStatus.IN_PROGRESS, job_metadata=merged)
            )
            result = await session.exec(stmt)  # type: ignore[call-overload]
            await session.flush()
            return result.rowcount == 1

    async def claim_suspended_for_cancel(self, job_id: UUID) -> bool:
        """Atomically flip SUSPENDED->CANCELLED; True iff this caller won.

        Mirror of ``claim_suspended_for_resume`` for the supersede/stop side of the
        race: a resume that already flipped the row to IN_PROGRESS keeps its run —
        an unconditional CANCELLED write here would clobber it and destroy its
        checkpoint mid-flight.
        """
        from sqlmodel import update

        async with session_scope() as session:
            stmt = (
                update(Job)
                .where(Job.job_id == job_id, Job.status == JobStatus.SUSPENDED)
                .values(status=JobStatus.CANCELLED, finished_timestamp=datetime.now(timezone.utc))
            )
            result = await session.exec(stmt)  # type: ignore[call-overload]
            await session.flush()
            return result.rowcount == 1

    async def queued_workflow_job_ids(self) -> list[UUID]:
        """Return the ids of every QUEUED workflow job (recovery sweeps + tests)."""
        async with session_scope() as session:
            stmt = select(Job.job_id).where(
                Job.status == JobStatus.QUEUED,
                Job.type == JobType.WORKFLOW,
            )
            result = await session.exec(stmt)
            return list(result.all())

    async def claim_queued_job(self, job_id: UUID) -> bool:
        """Atomically claim a QUEUED job for execution. Returns True if we won.

        Single-flight guard for the startup sweep: a conditional
        ``UPDATE job SET status=IN_PROGRESS WHERE job_id=? AND status='QUEUED'``
        means only ONE racer's update affects a row (``rowcount == 1``); every
        other concurrent sweeper sees ``rowcount == 0`` and must not enqueue.
        Works identically on SQLite and Postgres (a single-row conditional UPDATE
        is atomic on both), so two uvicorn workers booting against one DB cannot
        both re-run the same non-idempotent QUEUED job.
        """
        from sqlmodel import update

        async with session_scope() as session:
            stmt = (
                update(Job)
                .where(Job.job_id == job_id, Job.status == JobStatus.QUEUED)
                .values(status=JobStatus.IN_PROGRESS)
            )
            result = await session.exec(stmt)  # type: ignore[call-overload]
            await session.flush()
            return result.rowcount == 1

    async def sweep_orphans(self, *, lease_ttl_s: float = 30.0, require_heartbeat: bool = False) -> list[UUID]:
        """Reconcile GENUINELY orphaned IN_PROGRESS jobs (stale/absent heartbeat).

        Liveness-aware: only an IN_PROGRESS row whose heartbeat is older than
        ``lease_ttl_s`` (or never recorded) is treated as orphaned. A row with a
        FRESH heartbeat means a live owner is mid-run, so the sweep must NOT
        touch it — this is what stops a booting worker B from flipping worker A's
        actively-running job FAILED(worker_lost) under ``gunicorn -w N``.

        For a real orphan, mark it FAILED with a worker_lost error, stamp
        finished_timestamp, and append a terminal ``run_failed`` event so a
        reattacher always sees a clean end. QUEUED jobs are intentionally
        untouched (at-least-once: they get re-picked by a fresh worker).

        ``require_heartbeat`` skips rows that never recorded a heartbeat. A live run
        can carry none when a sibling replica still runs a version from before its
        path heartbeated, during a rolling upgrade, so a sweep after startup must not
        read that as death.

        ``deployment_copy`` jobs are never swept. No worker owns them and they never
        heartbeat: each deploy request advances its copy and the client's resend picks it
        up again, so a missing heartbeat is their normal state, not a lost owner.

        Returns the ids of the jobs transitioned to FAILED.
        """
        from sqlmodel import update

        error_payload = {"type": "worker_lost"}
        reconciled: list[UUID] = []
        async with session_scope() as session:
            stmt = select(Job).where(
                Job.status == JobStatus.IN_PROGRESS,
                or_(col(Job.type).is_(None), Job.type != JobType.DEPLOYMENT_COPY),
            )
            result = await session.exec(stmt)
            in_progress = list(result.all())
            now = datetime.now(timezone.utc)
            hb_expr = col(Job.job_metadata)["heartbeat_at"].as_string()
            for job in in_progress:
                if not self.is_lease_stale(job, lease_ttl_s=lease_ttl_s) or self.is_kept_alive_here(job.job_id):
                    # Live owner still heartbeating (or this very process, its beat late from a stalled loop).
                    continue
                prior_heartbeat = (job.job_metadata or {}).get("heartbeat_at")
                if require_heartbeat and prior_heartbeat is None:
                    continue
                heartbeat_unchanged = hb_expr.is_(None) if prior_heartbeat is None else hb_expr == prior_heartbeat
                claim = (
                    update(Job)
                    .where(
                        Job.job_id == job.job_id,
                        Job.status == JobStatus.IN_PROGRESS,
                        heartbeat_unchanged,
                    )
                    .values(
                        status=JobStatus.FAILED,
                        error=dict(error_payload),
                        finished_timestamp=now,
                    )
                )
                claim_result = await session.exec(claim)  # type: ignore[call-overload]
                if claim_result.rowcount == 1:
                    reconciled.append(job.job_id)
            await session.flush()
        # Why: append the terminal milestone via append_event (own session) so its seq-collision retry
        # applies — a collision with a concurrent appender can no longer roll back the whole sweep.
        for job_id in reconciled:
            await self.append_event(job_id, "run_failed", dict(error_payload))
        return reconciled

    async def sweep_input_deadlines(self) -> list[UUID]:
        """FAIL SUSPENDED runs whose human-input deadline has passed (LE-1452).

        A separate pass from ``sweep_orphans`` (which only touches IN_PROGRESS): selects
        SUSPENDED rows carrying an ``input_deadline_at`` in ``job_metadata`` that is now
        in the past and writes a terminal FAILED status with an ``input_timed_out`` error
        plus a durable terminal event, so a reattaching client sees a clean end. Rows
        without a stamped deadline (the setting was off at suspend) are left untouched.

        Returns the ids transitioned to FAILED.
        """
        from sqlmodel import update

        error_payload = {"type": "input_timed_out"}
        reconciled: list[UUID] = []
        async with session_scope() as session:
            result = await session.exec(select(Job).where(Job.status == JobStatus.SUSPENDED))
            now = datetime.now(timezone.utc)
            deadline_expr = col(Job.job_metadata)["input_deadline_at"].as_string()
            for job in result.all():
                deadline = (job.job_metadata or {}).get("input_deadline_at")
                if not deadline or self._parse_deadline(deadline) is None or self._parse_deadline(deadline) > now:
                    continue
                # A resume, a newer pause, or another sweeper can win after the
                # SELECT. Only the worker claiming this exact expired pause may
                # emit its terminal event and delete the checkpoint.
                claim = (
                    update(Job)
                    .where(
                        Job.job_id == job.job_id,
                        Job.status == JobStatus.SUSPENDED,
                        deadline_expr == deadline,
                    )
                    .values(status=JobStatus.FAILED, error=dict(error_payload), finished_timestamp=now)
                )
                claim_result = await session.exec(claim)  # type: ignore[call-overload]
                if claim_result.rowcount == 1:
                    reconciled.append(job.job_id)
            await session.flush()
        for job_id in reconciled:
            await self.append_event(job_id, "input_timed_out", dict(error_payload))
            # Why: a deadline timeout terminalizes the run, so its durable checkpoint is dead weight
            # that _all() keeps full-scanning (expires_at is never set); drop it like the cancel path.
            with contextlib.suppress(Exception):
                await self.delete_checkpoint(job_id, "graph")
        return reconciled

    @staticmethod
    def _parse_deadline(raw: str) -> datetime | None:
        try:
            parsed = datetime.fromisoformat(raw)
        except (ValueError, TypeError):
            return None
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)

    async def get_latest_jobs_by_asset_ids(self, asset_ids: Sequence[UUID | str]) -> dict[UUID, Job]:
        """Get the latest job for each asset ID in a single batch query.

        Args:
            asset_ids: List of asset IDs (UUID or string) to fetch jobs for

        Returns:
            Dictionary mapping asset_id (UUID) to the latest Job object
        """
        # Convert all asset_ids to UUID
        uuid_asset_ids = [UUID(aid) if isinstance(aid, str) else aid for aid in asset_ids]

        async with session_scope() as session:
            return await get_latest_jobs_by_asset_ids(session, uuid_asset_ids)

    async def cancel_in_flight_jobs_by_asset(
        self,
        asset_id: UUID | str,
        asset_type: str,
        *,
        user_id: UUID | None = None,
    ) -> list[UUID]:
        """Mark every queued / in-progress job for ``asset_id`` CANCELLED.

        Used by the asset-delete flows (KB, Memory Base, …) so an
        in-flight ingestion stops writing to (and thereby recreating)
        the asset's storage. The ingestion's own ``is_job_cancelled``
        poll picks up the new status and bails out via the cancelled
        handler.

        Returns the ids of the jobs transitioned. Empty list when
        nothing is in flight.
        """
        normalized_id = UUID(asset_id) if isinstance(asset_id, str) else asset_id
        async with session_scope() as session:
            stmt = select(Job).where(
                Job.asset_id == normalized_id,
                Job.asset_type == asset_type,
                col(Job.status).in_([JobStatus.QUEUED, JobStatus.IN_PROGRESS]),
            )
            if user_id is not None:
                stmt = stmt.where((Job.user_id == user_id) | (col(Job.user_id).is_(None)))
            result = await session.exec(stmt)
            jobs = list(result.all())
            if not jobs:
                return []
            now = datetime.now(timezone.utc)
            for job in jobs:
                job.status = JobStatus.CANCELLED
                job.finished_timestamp = now
                session.add(job)
            await session.flush()
            return [job.job_id for job in jobs]

    async def execute_with_status(
        self,
        job_id: UUID,
        run_coro_func,
        *args,
        mark_in_progress: bool = True,
        keep_alive: bool = False,
        owner: str | None = None,
        created_job: Job | None = None,
        **kwargs,
    ):
        """Wrapper that manages job status lifecycle around a coroutine.

        This function:
        1. Updates status to IN_PROGRESS before execution (unless ``mark_in_progress`` is
           False: the caller created the row IN_PROGRESS already)
        2. Executes the wrapped function
        3. Updates status to COMPLETED on success or FAILED on error
        4. Sets finished_timestamp when done

        Args:
            job_id: The job ID
            run_coro_func: The coroutine function to wrap
            *args: Positional arguments to pass to run_coro_func
            mark_in_progress: Write IN_PROGRESS before running. Keyword-only, and not
                passed on to run_coro_func.
            owner: this runner's lease owner, when it has one. Guards the terminal
                success write so a stale run cannot complete a row that has since
                been reconciled or re-claimed. Keyword-only, and not passed on to
                run_coro_func.
            keep_alive: Heartbeat the job through execution and the terminal status write,
                for a run outside the background runner, which heartbeats its own jobs.
                Insert the row with ``create_job(heartbeat=True)`` so the first heartbeat
                can wait one interval. Cleanup stops the heartbeat before returning or
                propagating a pause, which leaves the row IN_PROGRESS. run_coro_func must
                not write ``job_metadata``. Keyword-only, and not passed on to run_coro_func.
            created_job: The server-created row for a run starting immediately in this
                request. Reuses its admission metadata when ``mark_in_progress=False``.
                Queued, retried, or resumed work must load the current row instead.
            **kwargs: Keyword arguments to pass to run_coro_func

        Returns:
            The result from run_coro_func

        Raises:
            Exception: Re-raises any exception from run_coro_func after updating status
        """
        from lfx.log import logger

        from langflow.services.auth.context import get_current_auth_context, set_current_auth_context

        await logger.ainfo(f"Starting job execution: job_id={job_id}")

        previous_context = get_current_auth_context()
        keep_alive_started = False
        try:
            if mark_in_progress:
                await logger.adebug(f"Updating job {job_id} status to IN_PROGRESS")
                # Conditional on the row still being QUEUED and not already somebody
                # else's. An unconditional flip let a late starter drag a row that had
                # already finished back to IN_PROGRESS. Raised rather than returned,
                # and raised OUTSIDE the try below, so no handler writes a terminal
                # status onto a job another worker is now running.
                if not await self.begin_live_job(job_id, owner=owner):
                    msg = f"Job {job_id} is no longer claimable"
                    raise JobNotClaimable(msg)
                authorization_job = None
            else:
                authorization_job = created_job
            authorized_context = await self.authorize_job_start(job_id, job=authorization_job, owner=owner)
            if authorized_context is not None:
                set_current_auth_context(authorized_context)

            if keep_alive:
                await self.start_keep_alive(job_id, beat_now=False)
                keep_alive_started = True
            # Execute the wrapped function
            await logger.ainfo(f"Executing job function for job_id={job_id}")
            result = await run_coro_func(*args, **kwargs)

        except JobNotClaimable:
            # Claim loss is a handoff, not this runner's terminal verdict.
            raise

        except (PauseRequested, GraphPausedException):
            # A producer paused the run for human input. The runner suspends it
            # (SUSPENDED); do NOT write a terminal status here.
            await logger.adebug(f"Job {job_id} paused for human input")
            raise

        except AssertionError as e:
            # Handle missing required arguments
            await logger.aerror(f"Job {job_id} failed with AssertionError: {e}")
            await self._terminalize_or_log(job_id, JobStatus.FAILED, owner=owner)
            raise

        except asyncio.TimeoutError as e:
            # Handle timeout specifically
            await logger.aerror(f"Job {job_id} timed out: {e}")
            await self._terminalize_or_log(job_id, JobStatus.TIMED_OUT, owner=owner)
            raise

        except asyncio.CancelledError as exc:
            # Check the message code to determine if this was user-initiated or system-initiated
            if exc.args and exc.args[0] == "LANGFLOW_USER_CANCELLED":
                # User-initiated cancellation, update status to CANCELLED
                await logger.awarning(f"Job {job_id} was cancelled by user")
                await self._terminalize_or_log(job_id, JobStatus.CANCELLED, owner=owner)
            else:
                # System-initiated cancellation - update status to FAILED
                await logger.awarning(f"Job {job_id} was cancelled by system")
                await self._terminalize_or_log(job_id, JobStatus.FAILED, owner=owner)
            raise

        except Exception as e:
            # Handle any other error
            await logger.aexception(f"Job {job_id} failed with unexpected error: {e}")
            await self._terminalize_or_log(job_id, JobStatus.FAILED, owner=owner)
            raise
        else:
            # Update to COMPLETED
            await logger.ainfo(f"Job {job_id} completed successfully")
            if not await self.complete_live_job(job_id, owner=owner):
                # Something terminal landed under us, almost always a watchdog
                # reconciling this run as worker_lost after its heartbeat stalled.
                # The run really did finish, so this is worth seeing rather than
                # swallowing: the durable row keeps the terminal status that was
                # already reported to any reattached client.
                await logger.awarning(
                    f"Job {job_id} finished but its row was no longer live; leaving the terminal status already written"
                )
            return result
        finally:
            try:
                # The terminal write can wait for the application pool while this run stays live.
                if keep_alive_started:
                    await self.stop_keep_alive(job_id)
            finally:
                set_current_auth_context(previous_context)

    async def authorize_job_start(
        self, job_id: UUID, *, job: Job | None = None, owner: str | None = None
    ) -> AuthCredentialContext | None:
        """Revalidate originating database credentials before starting queued work."""
        from langflow.services.jobs.api_key_authorization import authorize_job_start

        return await authorize_job_start(self, job_id, job=job, owner=owner)

    async def _validate_ownership(self, job_id: UUID, user_id: UUID) -> Job:
        """Verify that a job exists and belongs to the specified user.

        Raises:
            ValueError: If the job is not found or is NOT owned by the user.
        """
        job = await self.get_job_by_job_id(job_id)
        if job is None:
            msg = f"Job {job_id} not found"
            raise ValueError(msg)
        if job.user_id is not None and job.user_id != user_id:
            msg = f"Access denied for job {job_id}"
            raise ValueError(msg)
        return job
