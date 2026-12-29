"""Admin endpoints that walk a superuser through moving this instance to a new Langflow instance.

Each step runs the verified command as a child process instead of calling its
functions here. The commands read their configuration from the environment, and the
moves write to a target this server is not configured for, so running them in this
process would change the server under the admin's feet.

The migration record lives in CONFIG_DIR/migrations, outside the database, because
the database is what moves.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

import anyio
import psutil
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from lfx.base.knowledge_bases.backends import is_local_backend
from lfx.base.knowledge_bases.backends.mongodb import mongodb_env_configured
from lfx.base.knowledge_bases.backends.postgres import postgres_env_configured
from lfx.log.logger import logger
from lfx.utils.file_path_security import flow_storage_scope, user_storage_scope
from pydantic import BaseModel, SecretStr, StringConstraints, ValidationError
from sqlalchemy.engine import make_url
from sqlmodel import select

from langflow.api.utils.migration_copies import (
    COPY_COMMANDS,
    DECISIONS,
    KEPT_EVENTS,
    blocking_code,
    copy_command,
    copy_environment,
    copy_outcome,
    shown,
)
from langflow.api.utils.migration_jobs import active_jobs, live_listeners
from langflow.api.utils.migration_pause import drained, is_paused, under_way
from langflow.api.utils.migration_probes import database_identity, location, probe_database, probe_files, probe_vectors
from langflow.api.utils.migration_runs import (
    RunActiveError,
    RunNotFoundError,
    cancel_run,
    follow_run,
    read_run,
    start_run,
)
from langflow.api.utils.migration_target import (
    CHECK_STEP,
    check_command,
    check_environment,
    check_outcome,
    mongodb_variables,
    opensearch_variables,
    start_settings,
)
from langflow.cli.integrity import count_values_under_fallback
from langflow.cli.migration_preflight import check_target_version
from langflow.services.auth.keyring import has_token_signing_key
from langflow.services.auth.utils import get_current_active_superuser, get_current_active_user
from langflow.services.database.models.file.model import File
from langflow.services.database.models.flow.model import Flow
from langflow.services.database.models.knowledge_base import KnowledgeBaseRecord
from langflow.services.database.models.user.model import User
from langflow.services.deps import get_db_service, get_settings_service, session_scope, session_scope_readonly
from langflow.utils.version import get_version_info

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Iterator
    from typing import BinaryIO
    from uuid import UUID

router = APIRouter(prefix="/migration", tags=["Migration"], include_in_schema=False)

Superuser = Annotated[User, Depends(get_current_active_superuser)]
SignedIn = Annotated[User, Depends(get_current_active_user)]

# Failing checks an admin may accept: the move stays safe, and what is left behind is known.
ACCEPTABLE_FINDINGS = frozenset(
    {"default superuser", "source: files", "source: knowledge bases", "source: vector counts"}
)
# The page never sends the target's key, so this check could only say "not checked". "Hand over the secret key" owns it.
_KEY_CHECK = "target key"
# How much of a failed command's stderr the record keeps.
_STDERR_LINES = 40
# Seconds a pause waits for the changes that were let in before it. Past that it is refused.
_DRAIN_SECONDS = 5
# How often a save that must not be lost is made again on a record another worker saved meanwhile.
_SAVE_TRIES = 5
# The steps after the check, in page order.
_LATER_STEPS = (
    "connect_target",
    "secret_key",
    "pause",
    "backup",
    "copy_database",
    "copy_knowledge_bases",
    "copy_files",
    "check_target",
    "start_target",
)
# A report line holds every check's problems, which can pass asyncio's 64 KiB default.
_LINE_LIMIT = 16 * 1024 * 1024
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
# How many hex characters of the key's SHA-256 the admin reads on the new instance.
_FINGERPRINT_LENGTH = 12
# How much of the database backup goes out at a time.
_CHUNK = 1024 * 1024
# ponytail: a destination's password and keys are held here, in this worker's memory, and nowhere else.
# A restart or a second worker has none, and the page asks for them again. Move them to an encrypted
# file or to Redis when a copy has to be able to start on any worker.
# "for" says which saved part each secret belongs to, so a copy never pairs one with another destination.
_secrets: dict[str, Any] = {"for": {}}
# The parts of the destination each copy writes to. The two later copies also change rows of the database.
_WRITES_TO = {
    "copy_database": ("database",),
    "copy_knowledge_bases": ("database", "vectors"),
    "copy_files": ("database", "files"),
}


class CheckRequest(BaseModel):
    target_version: str


class FindingRequest(BaseModel):
    name: str


class VectorsDestination(BaseModel):
    # OpenSearch comes once its copy takes the password from the environment and not from the command line.
    kind: Literal["pgvector"]


# The one shape of a bucket's endpoint that is tested and kept: http or https, a host, and at most a port and
# a path. The path takes no "%", which could spell the "@" and the "?" that are refused before it.
_PLAIN_ENDPOINT = re.compile(
    r"https?://(\[[0-9a-f:.]+\]|[a-z0-9.-]+)(:[0-9]{1,5})?(/[a-z0-9._~/+-]*)?", re.ASCII | re.IGNORECASE
)


class FilesDestination(BaseModel):
    bucket: str
    prefix: str
    access_key_id: SecretStr
    secret_access_key: SecretStr
    endpoint_url: str | None = None
    ca_bundle: str | None = None


class DestinationsRequest(BaseModel):
    # The address holds a password, so no error and no log line spells it out.
    database_url: SecretStr | None = None
    vectors: VectorsDestination | None = None
    files: FilesDestination | None = None


class FingerprintRequest(BaseModel):
    fingerprint: str


class BackupRequest(BaseModel):
    location: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class RunRequest(BaseModel):
    dry_run: bool = False


class ResumeRequest(BaseModel):
    # What the admin says before changes come back on, once the new instance was started.
    target_stopped: bool = False
    database_restored: bool = False


class AcceptRequest(BaseModel):
    # The admin read what the check of the copy found different, and it is what they expect.
    accept_differences: bool = False
    # The check whose report they read. A page sends back the run_id that the report came with.
    run_id: str | None = None


class DecisionRequest(BaseModel):
    step: str
    kind: str
    subject: str | None = None
    # The run whose report an acceptance was read from. A page sends back what the item's decision said.
    run_id: str | None = None


@router.get("")
async def get_migration(_admin: Superuser) -> dict[str, Any]:
    return await _state(_read_record())


@router.post("/checks")
async def run_checks(request: CheckRequest, admin: Superuser) -> StreamingResponse:
    """Run migration-preflight against this instance, one JSON line per check as it finishes.

    Read-only, so it is safe to run while the instance serves traffic.
    """
    _require_not_started(_read_record())
    # Admins paste what the target shows, such as "Langflow v1.13.0".
    version = re.sub(r"^(langflow\s+)?v?", "", request.target_version.strip(), flags=re.IGNORECASE)
    verdict = check_target_version(version)
    if verdict.status == "warn":
        raise HTTPException(status_code=422, detail={"code": "version_invalid"})
    if verdict.status == "fail":
        raise HTTPException(
            status_code=422, detail={"code": "version_older", "source_version": get_version_info()["version"]}
        )
    record = _read_record()
    live = record["steps"].get("check_source")
    # ponytail: two POSTs landing together can both start; both runs only read.
    if _is_live(live):
        raise HTTPException(
            status_code=409,
            detail={"code": "already_running", "by": live["started_by"], "started_at": live["started_at"]},
        )
    now = _now()
    record["target"] = {"version": version, "set_by": admin.username, "set_at": now}
    step: dict[str, Any] = {
        "status": "running",
        "started_by": admin.username,
        "started_at": now,
        "finished_at": None,
        "target_version": version,
        "exit_code": None,
        "pid": None,
        "report": None,
        "error": None,
    }
    record["steps"]["check_source"] = step
    _write_record(record)
    await logger.ainfo(f"Migration: user_id={admin.id} started the source checks against Langflow {version}")
    return _ClosingStream(_stream_checks(step), media_type="application/x-ndjson")


@router.post("/accepted-findings")
async def accept_finding(request: FindingRequest, admin: Superuser) -> dict[str, Any]:
    _require_not_started(_read_record())
    if request.name not in ACCEPTABLE_FINDINGS:
        raise HTTPException(status_code=400, detail={"code": "not_acceptable"})
    record = _read_record()
    check = _failing_checks(record).get(request.name)
    if check is None:
        raise HTTPException(status_code=400, detail={"code": "not_failing"})
    record["accepted_findings"] = [
        *(finding for finding in record["accepted_findings"] if finding["name"] != request.name),
        # Counts in a summary can stay the same while the affected resources change.
        {
            "name": request.name,
            "summary": check["summary"],
            "problems": check.get("problems", []),
            "accepted_by": admin.username,
            "accepted_at": _now(),
        },
    ]
    _write_record(record)
    await logger.ainfo(f"Migration: user_id={admin.id} accepted '{request.name}': {check['summary']}")
    return await _state(record)


@router.delete("/accepted-findings")
async def withdraw_finding(name: str, admin: Superuser) -> dict[str, Any]:
    record = _read_record()
    _require_not_started(record)
    record["accepted_findings"] = [finding for finding in record["accepted_findings"] if finding["name"] != name]
    _write_record(record)
    await logger.ainfo(f"Migration: user_id={admin.id} withdrew the acceptance of '{name}'")
    return await _state(record)


@router.post("/pause")
async def pause_changes(request: Request, admin: Superuser) -> dict[str, Any]:
    """Stop changes to this instance, so that what is copied next is all of it.

    Nothing is cancelled here. The admin ends what is still writing, then asks again.
    """
    record = _read_record()
    state = await _state(record)
    if record.get("pause"):
        # The moment the re-check and the copies are measured against stays the first one.
        return state
    if not record.get("pausing"):
        _require_unlocked(state, "pause")
        # Written first, so that no worker lets a new change in. Read again, with nothing awaited
        # before the write, so that what another request saved meanwhile is kept.

        def begin(record: dict[str, Any]) -> bool | None:
            if record.get("pause") or record.get("pausing"):
                return False
            # It is "pausing" until every change let in before it has ended. It refuses new changes
            # from now on and is a pause for nothing else, so no check or copy is measured against it.
            record["pausing"] = {"frozen_at": _now(), "frozen_by": admin.username}
            return None

        record = _save(begin)
        if record.get("pause"):
            return await _state(record)
    # One that another request still waits on, or that a stopped worker left behind, is waited on here as well.
    pausing = record["pausing"]
    # A server keeps a request going after its caller hangs up, so the wait listens for that itself.
    leaving = asyncio.create_task(_hung_up(request))
    try:
        refusal = await _still_writing(admin)
    except BaseException:
        # A request that is cut off while it waits must not leave a pause that nobody checked.
        _lift(pausing)
        raise
    finally:
        left = leaving.done()
        await _end(leaving)
    if refusal:
        _lift(pausing)
        raise HTTPException(status_code=409, detail=refusal)
    if left:
        # Nobody is there to read that changes are paused, so nobody would know to turn them back on.
        # ponytail: the pause that waited is lifted when the wait ends, so it refuses changes for at most
        # _DRAIN_SECONDS after the caller left. Race the wait against the listener to lift it at once.
        _lift(pausing)
    finished = False

    def finish(record: dict[str, Any]) -> bool:
        nonlocal finished
        # Another request may have resumed, or finished this pause, while this one waited. Its word stands.
        finished = record.get("pausing") == pausing
        if finished:
            # The instance is still from this moment. The re-check and the copies are measured against it.
            del record["pausing"]
            record["pause"] = {"frozen_at": _now(), "frozen_by": admin.username}
        return finished

    record = _save(finish)
    if finished:
        await logger.ainfo(f"Migration: user_id={admin.id} paused changes to this instance")
    if not record.get("pause"):
        # It was ended while this request waited: changes were turned back on, or another request for
        # the same pause was refused or cut off. Nothing is paused, and the answer must not read as if it were.
        raise HTTPException(status_code=409, detail={"code": "pause_ended"})
    return await _state(record)


@router.get("/pause")
async def pause_state(_user: SignedIn) -> dict[str, bool]:
    """Whether this instance refuses changes now, for the notice that every signed-in user sees on every page.

    Says nothing else of the move: who paused it and the rest of the record are the admin's.
    """
    return {"paused": is_paused()}


@router.delete("/pause")
async def resume_changes(admin: Superuser, request: ResumeRequest | None = None) -> dict[str, Any]:
    """End the pause. What was checked or copied during it no longer counts, because later changes are in none of it.

    Once the new instance was started, two instances would take changes. So the admin first says
    that the new instance is stopped. An instance on PostgreSQL shares its database with the new
    one, which has written to it since, so there the admin also says that the database is
    restored from the backup.
    """
    said = request or ResumeRequest()
    shared = make_url(get_db_service().database_url).get_backend_name() == "postgresql"
    ended = after_start = False

    def end(record: dict[str, Any]) -> bool:
        nonlocal ended, after_start
        # Both are worked out again on each try: another worker may have saved a start in between.
        ended, after_start = False, _started(record) is not None
        if after_start and not (said.target_stopped and (said.database_restored or not shared)):
            return False
        # A pause that still waited refuses changes as well, so it ends here too.
        paused, pausing = record.pop("pause", None), record.pop("pausing", None)
        ended = bool(paused or pausing)
        return ended

    # Done again on what another worker saved in between: turning changes back on must not be lost.
    record = _save(end)
    if after_start and not ended:
        raise HTTPException(status_code=409, detail={"code": "new_instance_running"})
    if ended:
        said_so = ""
        if after_start:
            said_so = ", saying that the new instance is stopped" + (" and the database restored" if shared else "")
        await logger.ainfo(f"Migration: user_id={admin.id} resumed changes to this instance{said_so}")
    return await _state(record)


@router.put("/destinations")
async def save_destinations(http_request: Request, admin: Superuser) -> dict[str, Any]:
    """Test where this instance's data will go, and save what was tested.

    A part that is sent replaces what was saved for it, whether it passed or not. A part
    that is left out stays as it was.
    """
    # Read and checked here, so that a body that fails is answered and never logged: it holds a password
    # and keys. The answer names each field that failed and repeats no value.
    try:
        request = DestinationsRequest.model_validate_json(await http_request.body())
    except ValidationError as exc:
        errors = exc.errors(include_url=False, include_context=False, include_input=False)
        detail = [{**error, "loc": ("body", *error["loc"])} for error in errors]
        raise HTTPException(status_code=422, detail=detail) from None
    # The new instance runs on the destination that is saved. Nothing here reads it or writes to it again,
    # so there is nothing to test and no secret to give back.
    _require_not_started(_read_record())
    instance = await _instance()
    needed = _needed_destinations(instance)
    sent = {"database": request.database_url, "vectors": request.vectors, "files": request.files}
    if unneeded := sorted(part for part in sent if sent[part] and part not in needed):
        raise HTTPException(status_code=422, detail={"code": "not_needed", "parts": unneeded})
    parts: dict[str, dict[str, Any]] = {}
    results: dict[str, dict[str, Any]] = {}
    # The secrets this request brought. This worker holds them only once every test is over: see below.
    brought: dict[str, Any] = {}
    # The database that knowledge bases sent alone were tested in, to compare with the saved one at the end.
    tested_in = None
    if request.database_url:
        address = brought["database_url"] = request.database_url.get_secret_value()
        results["database"] = await asyncio.to_thread(probe_database, address, get_db_service().database_url)
        parts["database"] = {"location": location(address), "identity": database_identity(address)}
    if request.vectors:
        # Knowledge bases go into the destination database. An instance already on PostgreSQL keeps them where
        # the server's own PGVECTOR_CONNECTION_STRING points, because that is where it reads them from afterwards.
        own = instance["database"]["type"] == "postgresql"
        # The address sent with them if it passed, or else the one this worker holds from an earlier save.
        held = _secrets if not request.database_url else brought if results["database"]["ok"] else {}
        # The variable's value holds a password. It goes to the test and nowhere else.
        address = os.getenv("PGVECTOR_CONNECTION_STRING") if own else held.get("database_url")
        if address and not own and not request.database_url:
            tested_in = database_identity(address)
        if own and not postgres_env_configured():
            # Nothing to enter again here: the server itself has to be told where its knowledge bases are.
            results["vectors"] = {
                "ok": False,
                "code": "pgvector_env_missing",
                "reason": "Set PGVECTOR_CONNECTION_STRING to the database this instance keeps its knowledge bases in, "
                "then restart Langflow.",
            }
        results["vectors"] = results.get("vectors") or (
            await asyncio.to_thread(probe_vectors, address)
            if address
            # No address is held. The one sent with them just failed its test, and they fail as it did.
            # Or none was sent, and the one from before a restart is gone.
            else results.get("database")
            or {"ok": False, "code": "secrets_missing", "reason": "Enter the database address again."}
        )
        parts["vectors"] = {"kind": request.vectors.kind}
    if files := request.files:
        endpoint = files.endpoint_url or None
        # An endpoint in any other shape can hold a user, a password or a token. The record would keep them and
        # the bucket's client repeats what it is given, so it is neither tested nor kept. Nothing can tell a
        # token from a host name or from a path, so those are kept as typed.
        plain = endpoint is None or bool(_PLAIN_ENDPOINT.fullmatch(endpoint))
        keys = brought["files"] = {
            "access_key_id": files.access_key_id.get_secret_value(),
            "secret_access_key": files.secret_access_key.get_secret_value(),
            "endpoint_url": endpoint if plain else None,
            "ca_bundle": files.ca_bundle or None,
        }
        results["files"] = (
            await probe_files(bucket=files.bucket, prefix=files.prefix, **keys)
            if plain
            else {
                "ok": False,
                "code": "bucket_unreachable",
                "reason": "Enter the endpoint as http(s)://host:port, with a path if the store needs one, and "
                "nothing else. A host name has only the letters a to z, digits, dots and hyphens. A user, a "
                "password or a query in it is not accepted. The access key and the secret key have their own "
                "fields.",
            }
        )
        parts["files"] = {"bucket": files.bucket, "prefix": files.prefix, "endpoint_url": keys["endpoint_url"]}
    # A test can take seconds. The record is read only now, so that what other requests saved meanwhile is kept.
    record = _read_record()
    # The start may have been confirmed while the tests ran.
    _require_not_started(record)
    saved = record.setdefault("destinations", {})
    before = (saved.get("database") or {}).get("identity")
    if "database" in parts and "vectors" not in parts and parts["database"]["identity"] != before:
        # What the knowledge bases' test found, it found in the database that this one replaces.
        saved.pop("vectors", None)
        saved.get("results", {}).pop("vectors", None)
    if tested_in and tested_in != before:
        # Another save replaced the database while the knowledge bases were tested in the one before it.
        # What they found there is not kept, and what is saved for them stays as that save left it.
        del parts["vectors"], results["vectors"]
    # How each test ended is kept, and the driver's own words are not: they can name the database user.
    outcomes = {part: {key: result[key] for key in result if key != "reason"} for part, result in results.items()}
    saved.update(parts, results={**saved.get("results", {}), **outcomes}, saved_by=admin.username, saved_at=_now())
    _write_record(record)
    # Held in the same step as the record is written, with nothing awaited since the last test. A save
    # that waited on a test cannot leave the record naming one destination while this worker holds the
    # secret of another. A part that failed is forgotten.
    for part, name in (("database", "database_url"), ("files", "files")):
        if part in parts:
            _hold(name, brought[name], results[part])
            if results[part]["ok"]:
                _secrets["for"][part] = dict(parts[part])
            else:
                _secrets["for"].pop(part, None)
    tested = ", ".join(f"{part} {outcome.get('code', 'ok')}" for part, outcome in outcomes.items())
    await logger.ainfo(f"Migration: user_id={admin.id} tested the destination: {tested}")
    return {**await _state(record), "results": results}


@router.post("/secret-key/verify")
async def verify_secret_key(request: FingerprintRequest, admin: Superuser) -> dict[str, Any]:
    """Confirm that the new instance holds this instance's secret key, without the key leaving either one.

    The admin reads the fingerprint on the new instance and pastes it here. An instance that
    starts on another key cannot open any saved credential, and says nothing about it.
    """
    record = _read_record()
    _require_not_started(record)
    key = get_settings_service().auth_settings.SECRET_KEY.get_secret_value()
    fingerprint = hashlib.sha256(key.encode()).hexdigest()[:_FINGERPRINT_LENGTH]
    # In constant time, so a refusal says nothing about how much of a guess was right.
    matches = hmac.compare_digest(request.fingerprint.strip().lower().encode(), fingerprint.encode())
    # The last answer stands: a key that stopped matching reopens the step.
    answer = "verified" if matches else "mismatch"
    record["secret_key"] = {f"{answer}_by": admin.username, f"{answer}_at": _now()}
    _write_record(record)
    if not matches:
        await logger.ainfo(f"Migration: user_id={admin.id} gave a secret key fingerprint that does not match")
        raise HTTPException(status_code=400, detail={"code": "fingerprint_mismatch"})
    await logger.ainfo(f"Migration: user_id={admin.id} confirmed the secret key on the new instance")
    return await _state(record)


@router.post("/backup/database")
async def download_database(admin: Superuser) -> StreamingResponse:
    """A consistent copy of this instance's SQLite database, for the admin to keep off this server."""
    record = _read_record()
    url = make_url(get_db_service().database_url)
    if url.get_backend_name() != "sqlite":
        raise HTTPException(status_code=409, detail={"code": "not_sqlite"})
    if not record.get("pause"):
        raise HTTPException(status_code=409, detail={"code": "not_paused"})
    name = f"langflow-backup-{datetime.now(timezone.utc):%Y%m%d}.db"
    return _ClosingStream(
        _database_copy(url.database, admin.id, record["pause"]["frozen_at"]),
        media_type="application/vnd.sqlite3",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.post("/steps/backup/confirm")
async def confirm_backup(request: BackupRequest, admin: Superuser) -> dict[str, Any]:
    """Record where the admin put the backup, which is the way back if the move goes wrong."""
    state = await _state(_read_record())
    _require_unlocked(state, "backup")
    record = _read_record()
    _require_not_started(record)
    downloaded = (record.get("backup") or {}).get("database_downloaded_at")
    # A SQLite database is backed up by the copy this server hands out, so without one from this pause
    # there is nothing to confirm. PostgreSQL is backed up with its own tools.
    if state["instance"]["database"]["type"] == "sqlite" and not _during_pause(record, downloaded):
        raise HTTPException(status_code=409, detail={"code": "database_not_downloaded"})
    record["backup"] = {
        **record.get("backup", {}),
        "location": request.location,
        "confirmed_by": admin.username,
        "confirmed_at": _now(),
    }
    _write_record(record)
    await logger.ainfo(f"Migration: user_id={admin.id} confirmed the backup of this instance")
    return await _state(record)


@router.post(f"/steps/{CHECK_STEP}/runs", status_code=202)
async def start_check(admin: Superuser) -> dict[str, str]:
    """Start the check of the copy: Langflow's own integrity check, pointed at what the copies wrote.

    It runs before the new instance is started, while the destination holds what the copies left
    there and nothing else, so a copy that went well reads the same as this instance. It reads the
    destination and writes nothing there. Like a copy it is a process of its own, followed and
    stopped through the same two routes.
    """
    record = _read_record()
    state = await _state(record)
    _require_unlocked(state, CHECK_STEP)
    _require_reached(state, CHECK_STEP)
    # The new instance has written to the destination since, so it no longer reads as the copies left it.
    _require_not_started(record)
    needed, skipped = _needs(state["instance"])
    if skipped["copy_database"]:
        # The copy of the database asks this. An instance that is already on PostgreSQL has no such copy.
        await _require_no_values_under_fallback()
    let_in = _check_reads(record, needed)
    # The knowledge base store has no secret of its own: it is the destination database.
    if not _destination_secrets_available(let_in["destination"]):
        raise HTTPException(status_code=409, detail={"code": "secrets_missing"})
    # The new instance has folders of its own. The check is given an empty one, so that it reads
    # nothing of this instance's. The folder stays empty: the check only reads, and it saves no key.
    folder = _record_path().parent / "new-instance"
    folder.mkdir(parents=True, exist_ok=True)
    files = state["instance"]["files"]
    try:
        env = check_environment(
            _source_env(), _secrets, let_in["destination"], files if files["storage"] == "s3" else None, str(folder)
        )
    except KeyError as exc:
        raise HTTPException(status_code=409, detail={"code": "secrets_missing"}) from exc
    try:
        run_id = await start_run(CHECK_STEP, check_command(), env, started_by=admin.username)
    except RunActiveError as exc:
        raise HTTPException(status_code=409, detail={"code": "run_active"}) from exc
    still_let_in = False

    def admit(record: dict[str, Any]) -> bool:
        nonlocal still_let_in
        # The record as it is now: changes may have been turned back on while the command was started.
        still_let_in = _check_reads(record, needed) == let_in
        if still_let_in:
            record["steps"][CHECK_STEP] = {
                "run_id": run_id,
                "status": "running",
                "started_by": admin.username,
                "started_at": read_run(run_id)["started_at"],
                "finished_at": None,
                # What it reads. A check of another pause, or of another destination, says nothing of this move.
                "pause": let_in["pause"],
                "destination": let_in["destination"],
                # What this instance had to move, as it stood now: paused, and with no new instance running.
                # On PostgreSQL the new instance will write to the database that this server reads these from.
                "needed": needed,
                "skipped": {step: reason for step, reason in skipped.items() if reason},
                "report": None,
                "error": None,
            }
        return still_let_in

    try:
        _save(admit)
    except Exception:
        # The record says nothing of the command, so nothing could follow it or stop it later.
        await cancel_run(run_id)
        why = "its run could not be saved, so it was stopped"
        await logger.ainfo(f"Migration: user_id={admin.id} started {_copy(CHECK_STEP)} and {why} (run {run_id})")
        raise
    if not still_let_in:
        # Changes were turned back on, or another destination was saved, between the look above and the save.
        await cancel_run(run_id)
        why = "what let it in had changed, so it was stopped"
        await logger.ainfo(f"Migration: user_id={admin.id} started {_copy(CHECK_STEP)} after {why} (run {run_id})")
        raise HTTPException(status_code=409, detail={"code": "state_changed"})
    await logger.ainfo(f"Migration: user_id={admin.id} started {_copy(CHECK_STEP)} (run {run_id})")
    return {"run_id": run_id}


@router.post(f"/steps/{CHECK_STEP}/confirm")
async def accept_differences(admin: Superuser, request: AcceptRequest | None = None) -> dict[str, Any]:
    """Record that the admin read what the check of the copy found different, and that it is what they expect.

    A report that matches needs no word: its step is done as it is. One with a difference keeps
    the start of the new instance waiting until the admin copies again or says this. A knowledge
    base can have been left behind on purpose.
    """
    state = await _state(_read_record())
    record = _read_record()
    _require_reached_now(state, record, CHECK_STEP)
    check = _counting_check(record)
    if not check or not check["report"]:
        raise HTTPException(status_code=409, detail={"code": "not_checked"})
    if check["report"]["ok"] or check.get("confirmed_at"):
        # Nothing differs, or what differs was accepted already.
        return await _state(record)
    if not (request and request.accept_differences):
        raise HTTPException(status_code=409, detail={"code": "differences"})
    if request.run_id != check["run_id"]:
        # Another check has ended since the page showed its report, and nobody read what this one found.
        raise HTTPException(status_code=409, detail={"code": "report_changed"})
    different = [row["name"] for row in check["report"]["checks"] if not row["same"]]
    check.update(confirmed_by=admin.username, confirmed_at=_now(), accepted_differences=different)
    _write_record(record)
    # A report with no check in it did not pass either, and has no name to give.
    named = ", ".join(different) or "a report with no check in it"
    await logger.ainfo(f"Migration: user_id={admin.id} accepted what {_copy(CHECK_STEP)} found different: {named}")
    return await _state(record)


@router.post("/steps/start_target/confirm")
async def confirm_start(admin: Superuser) -> dict[str, Any]:
    """Record that the admin started the new instance on what the copies wrote. This ends the move.

    It is the one-way point. From here a copy would write over what the new instance has written
    since, so no copy starts while this stands, and the destination stays the one that was checked.
    """
    state = await _state(_read_record())
    record = _read_record()
    _require_reached_now(state, record, "start_target")
    if _started(record):
        # Said already in this pause.
        return await _state(record)
    record["steps"]["start_target"] = {
        "confirmed_by": admin.username,
        "confirmed_at": _now(),
        # The pause it was confirmed in. A start that another pause saw belongs to a move that was given up.
        "pause": record["pause"]["frozen_at"],
    }
    _write_record(record)
    await logger.ainfo(f"Migration: user_id={admin.id} confirmed that the new instance was started")
    return await _state(record)


async def _require_no_values_under_fallback() -> None:
    """Refuse while a stored value is under a fallback key: the new instance is started with the active key alone."""
    try:
        # The read-only scope logs nothing, where session_scope would log the error with its text first.
        async with session_scope_readonly() as session:
            count = await count_values_under_fallback(session)
    except Exception as exc:  # noqa: BLE001
        # Fail closed. A driver error can carry a secret, so only its type is logged.
        await logger.awarning(f"Migration: the check for values under a fallback key failed ({type(exc).__name__})")
        raise HTTPException(status_code=409, detail={"code": "fallback_check_failed"}) from None
    if count:
        raise HTTPException(status_code=409, detail={"code": "values_under_fallback_key", "count": count})


@router.post("/steps/{step_id}/runs", status_code=202)
async def start_copy(step_id: str, admin: Superuser, request: RunRequest | None = None) -> dict[str, str]:
    """Start a copy. It is a process of its own, so it keeps going when this request and the page are gone."""
    if step_id not in COPY_COMMANDS:
        raise HTTPException(status_code=404, detail={"code": "unknown_step"})
    dry_run = bool(request and request.dry_run)
    if dry_run and step_id == "copy_database":
        # convert-sqlite-to-postgres has no way to try a copy without making it.
        raise HTTPException(status_code=422, detail={"code": "no_dry_run"})
    record = _read_record()
    state = await _state(record)
    _require_unlocked(state, step_id)
    _require_reached(state, step_id)
    # The new instance runs on what the copies wrote. Another copy would write over what it has written since.
    _require_not_started(record)
    if step_id == "copy_database":
        await _require_no_values_under_fallback()
    if step_id == "copy_knowledge_bases" and _unreadable_here(state["instance"]):
        # Asked here whatever the step reads: a copy that was made says nothing of how the server was started since.
        raise HTTPException(status_code=409, detail={"code": "pgvector_env_missing"})
    let_in = _lets_in(record, step_id)
    # The knowledge base store has no secret of its own: it is the destination database.
    if not _destination_secrets_available(let_in["destination"]):
        # This worker was never given the destination that is saved, or it restarted since, or it holds the
        # secrets of an earlier one. The page asks for it again.
        raise HTTPException(status_code=409, detail={"code": "secrets_missing"})
    try:
        env = copy_environment(step_id, _source_env(), _secrets)
    except KeyError as exc:
        raise HTTPException(status_code=409, detail={"code": "secrets_missing"}) from exc
    argv = copy_command(step_id, record.get("destinations", {}), record.get("decisions", []), dry_run=dry_run)

    def reserve() -> Callable[[], Any]:
        check = None

        def invalidate(record: dict[str, Any]) -> None:
            nonlocal check
            if _lets_in(record, step_id) != let_in:
                raise HTTPException(status_code=409, detail={"code": "state_changed"})
            # A child may write before spawn returns. Close the cutover gate now, under the record's
            # generation check, so either the start wins and no child spawns, or this copy wins and
            # the start waits for another check. Cancelling a child afterwards cannot undo its writes.
            check = record["steps"].pop(CHECK_STEP, None)

        def put_back(record: dict[str, Any]) -> bool:
            # The command could not run, so the destination is as the check read it. Whether the check
            # still counts is worked out from the record each time, as for any check.
            return check is not None and record["steps"].setdefault(CHECK_STEP, check) is check

        _save(invalidate)
        return lambda: _save(put_back)

    try:
        run_id = await start_run(step_id, argv, env, started_by=admin.username, before_spawn=reserve)
    except RunActiveError as exc:
        raise HTTPException(status_code=409, detail={"code": "run_active"}) from exc
    still_let_in = False

    def admit(record: dict[str, Any]) -> bool:
        nonlocal still_let_in
        # The record as it is now: another request may have saved it while the command was started. When
        # another worker saves it between this look and the save below, the save is refused, and the look
        # is taken again on what that worker saved.
        still_let_in = _lets_in(record, step_id) == let_in
        if still_let_in:
            # It writes to the destination again, so a check of what was there says nothing of what will be.
            # No check runs now: one run is live at a time.
            record["steps"].pop(CHECK_STEP, None)
            record["steps"][step_id] = {
                "run_id": run_id,
                "status": "running",
                "dry_run": dry_run,
                "started_by": admin.username,
                "started_at": read_run(run_id)["started_at"],
                "finished_at": None,
                "pause": let_in["pause"],
                "destination": let_in["destination"],
                "report": None,
                "error": None,
                "decision_needed": None,
            }
        return still_let_in

    try:
        _save(admit)
    except Exception:
        # The record says nothing of the command, so nothing could follow it or stop it later.
        await cancel_run(run_id)
        why = "its run could not be saved, so it was stopped"
        await logger.ainfo(f"Migration: user_id={admin.id} started {_copy(step_id)} and {why} (run {run_id})")
        raise
    if not still_let_in:
        # Changes were turned back on, or another destination was saved, between the check above and the
        # save. A copy of what the record now asks for has to pass that check itself.
        await cancel_run(run_id)
        why = "what let it in had changed, so it was stopped"
        await logger.ainfo(f"Migration: user_id={admin.id} started {_copy(step_id)} after {why} (run {run_id})")
        raise HTTPException(status_code=409, detail={"code": "state_changed"})
    what = f"a test run of {_copy(step_id)}" if dry_run else _copy(step_id)
    await logger.ainfo(f"Migration: user_id={admin.id} started {what} (run {run_id})")
    return {"run_id": run_id}


@router.get("/steps/{step_id}/runs/{run_id}/events")
async def follow_copy(step_id: str, run_id: str, _admin: Superuser, after: int = 0) -> StreamingResponse:
    """The events of a run that come after the one numbered `after`, each as it happens, down to its end.

    A page that goes away stops nothing, and asks again from the last event it saw.
    """
    _find_run(step_id, run_id)
    return StreamingResponse(
        (_event(event) async for event in follow_run(run_id, after)), media_type="application/x-ndjson"
    )


@router.delete("/steps/{step_id}/runs/{run_id}", status_code=202)
async def stop_copy(step_id: str, run_id: str, admin: Superuser) -> dict[str, str]:
    """Stop a run. Every copy can be started again."""
    if _find_run(step_id, run_id)["status"] == "running":
        await logger.ainfo(f"Migration: user_id={admin.id} stopped {_copy(step_id)} (run {run_id})")
        await cancel_run(run_id)
    return {"run_id": run_id}


@router.post("/decisions")
async def decide(request: DecisionRequest, admin: Superuser) -> dict[str, Any]:
    """Record what the admin decided about a copy: an option for its next run, or a failed item to accept as it is."""
    record = _read_record()
    _require_not_started(record)
    decision = _decision(request)
    latest = (record["steps"].get(request.step) or {}).get("run_id")
    if decision["subject"] and (not request.run_id or request.run_id != latest):
        # The copy was made again since the report this acceptance was read from, so it is consent to
        # something the admin has not seen. The page reads the state again.
        raise HTTPException(status_code=409, detail={"code": "report_changed"})
    made = {**decision, "run_id": _reported_by(record, decision), "by": admin.username, "at": _now()}
    record["decisions"] = [*_other_decisions(record, decision), made]
    _write_record(record)
    await logger.ainfo(f"Migration: user_id={admin.id} decided {_named(decision)}")
    return await _state(record)


@router.delete("/decisions")
async def withdraw_decision(request: DecisionRequest, admin: Superuser) -> dict[str, Any]:
    record = _read_record()
    _require_not_started(record)
    decision = _decision(request)
    record["decisions"] = _other_decisions(record, decision)
    _write_record(record)
    await logger.ainfo(f"Migration: user_id={admin.id} withdrew the decision {_named(decision)}")
    return await _state(record)


def _decision(request: DecisionRequest) -> dict[str, Any]:
    """What a request decides, or a refusal when its step has no such decision to make."""
    kind = DECISIONS.get(request.kind)
    if not kind or kind["step"] != request.step:
        raise HTTPException(status_code=400, detail={"code": "unknown_decision"})
    # An option holds for the whole step. An accepted item has to be named.
    accepts_an_item = kind["option"] is None
    if accepts_an_item and not request.subject:
        raise HTTPException(status_code=400, detail={"code": "subject_missing"})
    return {"step": request.step, "kind": request.kind, "subject": request.subject if accepts_an_item else None}


def _reported_by(record: dict[str, Any], decision: dict[str, Any]) -> str | None:
    """The run whose report an acceptance is consent to: the step's latest, when its report lists the item.

    An option is for every run, so it names none. Nor does the acceptance of something the latest report
    does not say, such as an item of a run that is still going: it is kept, and accepts nothing.
    """
    if not decision["subject"]:
        return None
    run = record["steps"].get(decision["step"]) or {}
    listed = (run.get("report") or {}).get("attention") or []
    answer = {"kind": decision["kind"], "subject": decision["subject"]}
    return run["run_id"] if any(item["decision"] == answer for item in listed) else None


def _other_decisions(record: dict[str, Any], decision: dict[str, Any]) -> list[dict[str, Any]]:
    return [made for made in record.get("decisions", []) if any(made[key] != decision[key] for key in decision)]


def _named(decision: dict[str, Any]) -> str:
    """A decision as an audit line names it. A subject is quoted, so one with a line break in it stays on its line."""
    about = f": {decision['subject']!r}" if decision["subject"] else ""
    return f"'{decision['kind']}' for {_copy(decision['step'])}{about}"


def _copy(step_id: str) -> str:
    """A step with a run as an audit line names it, such as "the copy of the knowledge bases"."""
    if step_id == CHECK_STEP:
        return "the check of the copy"
    return f"the copy of the {step_id.removeprefix('copy_').replace('_', ' ')}"


def _lets_in(record: dict[str, Any], step_id: str) -> dict[str, Any]:
    """What a copy is let in for.

    That is the pause that is on, the saved parts of the destination it writes to, and that no new
    instance was started in that pause.
    """
    return {
        "pause": (record.get("pause") or {}).get("frozen_at"),
        "destination": _destination(record, step_id),
        "started": _started(record) is not None,
    }


def _check_reads(record: dict[str, Any], needed: list[str]) -> dict[str, Any]:
    """What the check of the copy is let in for, as _lets_in says it for a copy.

    It reads each part of the destination that this instance needs. A part that is saved and has no use
    any more, such as a bucket for files that are gone, is not read, and no secret is asked for it.
    """
    saved = record.get("destinations", {})
    return {
        "pause": (record.get("pause") or {}).get("frozen_at"),
        "destination": {part: saved[part] for part in needed if part in saved},
        "started": _started(record) is not None,
    }


def _find_run(step_id: str, run_id: str) -> dict[str, Any]:
    """The status of a run of this step. A step keeps its latest run only, so an earlier one is not found."""
    try:
        run = read_run(run_id)
    except RunNotFoundError:
        run = None
    if not run or run["step_id"] != step_id:
        raise HTTPException(status_code=404, detail={"code": "run_not_found"})
    return run


async def _settle_runs(record: dict[str, Any]) -> None:
    """Write down how a copy or the check of the copy ended, the first time anything reads the record after.

    A run belongs to no request, so nothing waits for it to end. Its events are read
    once, here, and the record keeps what a page needs to draw the step.
    """
    for step_id in (*COPY_COMMANDS, CHECK_STEP):
        step = record["steps"].get(step_id)
        if not step or step["status"] != "running":
            continue
        try:
            run = read_run(step["run_id"])
            if run["status"] == "running":
                continue
            events = {
                event["event"]: event async for event in follow_run(step["run_id"]) if event.get("event") in KEPT_EVENTS
            }
        except RunNotFoundError:
            # Its files are gone, so all that can be said is that it did not finish.
            run, events = {"status": "interrupted", "finished_at": None}, {}
        if step_id == CHECK_STEP:
            here = (record["steps"].get("check_source") or {}).get("report") or {"checks": []}
            accepted = set(_failing_checks(record)) - set(_blocking_findings(record))
            step.update(check_outcome(run, events, here["checks"], accepted))
        else:
            step.update(copy_outcome(step_id, run, events))

        def settle(saved: dict[str, Any], step_id: str = step_id, step: dict[str, Any] = step) -> bool:
            # Saved into the record as it is now: a request that read it earlier may have saved a change since.
            same_run = (saved["steps"].get(step_id) or {}).get("run_id") == step["run_id"]
            if same_run:
                saved["steps"][step_id] = step
            return same_run

        _save(settle)


def _hold(name: str, secret: Any, result: dict[str, Any]) -> None:
    """Keep a destination's secret while its test passes, and forget it when it does not."""
    if result["ok"]:
        _secrets[name] = secret
    else:
        _secrets.pop(name, None)


class _ClosingStream(StreamingResponse):
    """A streamed response that closes its source when it ends, however it ends.

    A client that goes away leaves the source waiting to send, and what the source cleans
    up would stay until the garbage collector found it.
    """

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.body_iterator.aclose()


async def _database_copy(database: str, user_id: UUID, paused_at: str) -> AsyncIterator[bytes]:
    """The bytes of a copy of the SQLite database. The copy is deleted whether or not all of it went out."""
    # ponytail: the copy needs as much free space as the database, in the system's temporary folder.
    folder = Path(tempfile.mkdtemp(prefix="langflow-backup-"))
    try:
        # Closed and deleted without waiting on anything, so that it also happens when the request is cancelled.
        with await anyio.to_thread.run_sync(_copy_database, database, folder / "langflow.db") as copy:
            while chunk := await anyio.to_thread.run_sync(copy.read, _CHUNK):
                yield chunk
        same_pause = False

        def stamp(record: dict[str, Any]) -> bool:
            nonlocal same_pause
            # A download from an earlier pause lacks the changes made after it ended.
            same_pause = (record.get("pause") or {}).get("frozen_at") == paused_at
            if same_pause:
                # Reached once every byte went out during the same pause.
                record.setdefault("backup", {})["database_downloaded_at"] = _now()
            return same_pause

        _save(stamp)
        if same_pause:
            await logger.ainfo(f"Migration: user_id={user_id} downloaded a backup of the database")
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _copy_database(database: str, copy: Path) -> BinaryIO:
    # Copying the file itself can miss what SQLite still holds in its write-ahead log.
    with contextlib.closing(sqlite3.connect(database)) as connection:
        connection.execute("VACUUM INTO ?", (str(copy),))
    return copy.open("rb")


async def _stream_checks(step: dict[str, Any]) -> AsyncIterator[bytes]:
    env = _source_env()
    # The page never sends the target's key, and the run takes none from the server's own environment.
    env.pop("LANGFLOW_TARGET_SECRET_KEY_FILE", None)
    stderr: deque[str] = deque(maxlen=_STDERR_LINES)
    process = drain = None

    def keep(record: dict[str, Any]) -> bool:
        # A run that ends after another run took the record leaves that run's step alone.
        if (record["steps"].get("check_source") or {}).get("started_at") != step["started_at"]:
            return False
        record["steps"]["check_source"] = step
        return True

    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "langflow",
            "migration-preflight",
            "--json",
            "--target-version",
            step["target_version"],
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=_LINE_LIMIT,
        )
        # The record names the child, so any worker can tell whether the run is still live.
        step["pid"] = process.pid
        _save(keep)
        drain = asyncio.create_task(_collect(process.stderr, stderr))
        async for line in process.stdout:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("event") == "check" and event["check"]["name"] == _KEY_CHECK:
                continue
            if event.get("event") == "report":
                event["checks"] = [check for check in event["checks"] if check["name"] != _KEY_CHECK]
                step["report"] = event
            yield _event(event)
        step["exit_code"] = await process.wait()
        await drain
        if step["report"] is None:
            step["status"] = "failed"
            step["error"] = _ANSI.sub("", "".join(stderr)) or f"migration-preflight exited with {step['exit_code']}"
            yield _event({"event": "error", "message": step["error"]})
        else:
            step["status"] = "done"
    finally:
        # Stopped and reaped first, so neither cancellation nor a record that fails to save
        # can leave the child running or unreaped.
        if drain:
            drain.cancel()
        if process:
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
            with anyio.CancelScope(shield=True):
                await process.wait()
        if drain:
            with anyio.CancelScope(shield=True), contextlib.suppress(asyncio.CancelledError):
                await drain
        if step["status"] == "running":
            step["status"] = "cancelled"
        step["finished_at"] = _now()
        _save(keep)


def _event(event: dict[str, Any]) -> bytes:
    # A blank line after each event, as Langflow's other streams send them.
    return (json.dumps(event) + "\n\n").encode()


async def _collect(stream: asyncio.StreamReader, lines: deque[str]) -> None:
    async for line in stream:
        lines.append(line.decode(errors="replace"))


def _source_env() -> dict[str, str]:
    """The environment that points a command at the instance this server runs."""
    settings_service = get_settings_service()
    settings = settings_service.settings
    return {
        **os.environ,
        "LANGFLOW_DATABASE_URL": get_db_service().database_url,
        "LANGFLOW_CONFIG_DIR": str(settings.config_dir),
        "LANGFLOW_KNOWLEDGE_BASES_DIR": str(settings.knowledge_bases_dir),
        "LANGFLOW_SECRET_KEY": settings_service.auth_settings.SECRET_KEY.get_secret_value(),
        # The default superuser check reads it, so the run reports on the value this server runs with.
        "LANGFLOW_AUTO_LOGIN": str(settings_service.auth_settings.AUTO_LOGIN).lower(),
    }


def _is_live(check: dict[str, Any] | None) -> bool:
    """Whether a recorded run is still going: it says running and its child still exists."""
    # ponytail: a pid reused after a restart reads as live until that process ends.
    return bool(check and check["status"] == "running" and check.get("pid") and psutil.pid_exists(check["pid"]))


async def _state(record: dict[str, Any]) -> dict[str, Any]:
    check = record["steps"].get("check_source")
    if check and check["status"] == "running" and not _is_live(check):
        # The server restarted mid-run, or the run's request was dropped.
        check["status"] = "cancelled"
    await _settle_runs(record)
    instance = await _instance()
    blocking = _blocking_findings(record)
    # A page is given each copy with what it may decide about it and what was decided. The record is not changed.
    decisions = record.get("decisions", [])
    copies = {step: shown(step, record["steps"][step], decisions) for step in COPY_COMMANDS if step in record["steps"]}
    steps = _steps(instance, record, blocking)
    reached = next(step for step in steps if step["id"] == "start_target")["state"] != "locked"
    runs = {**record["steps"], **copies}
    check = record["steps"].get(CHECK_STEP)
    counted = _counting_check(record)
    if check and check["status"] != "running" and not counted:
        # A page is given the check only while it counts, or still runs and can be stopped. One of another
        # pause, of another destination or older than a copy says nothing of what the destination holds now.
        del runs[CHECK_STEP]
    needed = counted["needed"] if counted else _needed_destinations(instance)
    return {
        "instance": instance,
        "record": {**record, "steps": runs},
        "steps": steps,
        "destination_secrets_available": _destination_secrets_available(
            {part: saved for part, saved in (record.get("destinations") or {}).items() if part in needed}
        ),
        "blocking_findings": blocking,
        "acceptable_checks": sorted(ACCEPTABLE_FINDINGS),
        # A new instance starts on finished copies, so its settings are given once the start is reached.
        "start": {"settings": _start_settings(instance, record) if reached else []},
    }


async def _instance() -> dict[str, Any]:
    """What this instance runs on, which decides the steps it needs."""
    settings = get_settings_service().settings
    url = make_url(get_db_service().database_url)
    database: dict[str, Any] = {"type": url.get_backend_name()}
    if database["type"] == "sqlite":
        database["path"] = url.database
    else:
        # Never the user or password.
        database["location"] = location(get_db_service().database_url)
    async with session_scope() as session:
        knowledge_bases = (
            await session.exec(select(KnowledgeBaseRecord.backend_type, KnowledgeBaseRecord.backend_config))
        ).all()
        has_files = (await session.exec(select(File.id).limit(1))).first() is not None
        # relocate-files copies from the folder of each user and each flow, and from no other.
        namespaces = {
            namespace
            for model, typed_scope in ((User, user_storage_scope), (Flow, flow_storage_scope))
            for identifier in await session.exec(select(model.id))
            for namespace in (str(identifier), typed_scope(identifier))
        }
    if settings.storage_type.lower() == "s3":
        files = {
            "storage": "s3",
            "bucket": settings.object_storage_bucket_name,
            "prefix": settings.object_storage_prefix,
            "local": False,
        }
    else:
        # Local storage keeps files under CONFIG_DIR, and any other type falls back to it.
        files = {
            "storage": "local",
            "folder": str(settings.config_dir),
            "local": has_files or _has_uploads(Path(settings.config_dir), namespaces),
        }
    # Where the key lives decides how the admin carries it over. Never the key, and never its
    # fingerprint: one that is handed out would pass the check without anyone reading the new instance.
    secret_key = {"source": "file", "path": str(Path(get_settings_service().auth_settings.CONFIG_DIR) / "secret_key")}
    if os.environ.get("LANGFLOW_SECRET_KEY"):
        secret_key = {"source": "env"}
    return {
        "version": get_version_info()["version"],
        "database": database,
        "knowledge_bases": {
            "folder": str(Path(settings.knowledge_bases_dir).expanduser()) if settings.knowledge_bases_dir else None,
            "local": any(is_local_backend(backend, config) for backend, config in knowledge_bases),
            # Variable names (never values) the remote knowledge bases read on the new instance. MongoDB
            # Atlas counts without one too: it may be the only store the new instance could start with.
            "environment_variables": sorted(
                {
                    *opensearch_variables(knowledge_bases),
                    *mongodb_variables([*knowledge_bases, *([("mongodb", None)] if mongodb_env_configured() else [])]),
                }
            ),
        },
        "files": files,
        "secret_key": secret_key,
    }


def _needed_destinations(instance: dict[str, Any]) -> list[str]:
    """The parts of a destination this instance has to name: one for each thing it keeps on its own disk."""
    needs = {
        "database": instance["database"]["type"] != "postgresql",
        "vectors": instance["knowledge_bases"]["local"],
        "files": instance["files"]["local"],
    }
    return [part for part, needed in needs.items() if needed]


def _has_uploads(folder: Path, namespaces: set[str]) -> bool:
    """Whether CONFIG_DIR holds files relocate-files would copy.

    The v1 routes save uploads under a flow's id with no File row. relocate-files
    copies the regular files directly inside each user's and each flow's folder, so
    a folder left by a deleted flow, or files in a subfolder, do not count.
    """
    if not folder.is_dir():
        return False
    return any(
        child.name in namespaces and child.is_dir() and any(entry.is_file() for entry in child.iterdir())
        for child in folder.iterdir()
    )


def _steps(instance: dict[str, Any], record: dict[str, Any], blocking: list[str]) -> list[dict[str, Any]]:
    check = record["steps"].get("check_source") or {}
    if check.get("status") != "done":
        first = {"id": "check_source", "state": "current", "reason": None}
    elif blocking:
        first = {"id": "check_source", "state": "blocked", "reason": "blocking_findings"}
    else:
        first = {"id": "check_source", "state": "done", "reason": None}
    needed, skipped = _needs(instance)
    if checked := _counting_check(record):
        # Settled when the copy was checked. The admin starts the new instance before saying so, and what
        # it writes into a database it shares with this instance is its own: no reason to name a
        # destination or to copy.
        needed, skipped = checked["needed"], {**dict.fromkeys(skipped), **checked["skipped"]}
    # What each later step says for itself.
    backup = record.get("backup") or {}
    own = {
        "connect_target": _connect_step(record, needed),
        "secret_key": _secret_key_step(record),
        "pause": _pause_step(record, blocking),
        # A backup made in an earlier pause lacks whatever changed since.
        "backup": ("done", None) if _during_pause(record, backup.get("confirmed_at")) else ("current", None),
        **{step: _copy_step(record, step) for step in COPY_COMMANDS},
        CHECK_STEP: _check_step(record),
        "start_target": _start_step(record),
    }
    unreadable_here = _unreadable_here(instance)
    steps = [first]
    # The first step neither done nor skipped is the one to do now. A later step that has not started
    # waits for it, and one that has started keeps saying where it stands.
    frontier_open = first["state"] == "done"
    for step in _LATER_STEPS:
        state, reason = own[step]
        # A step whose command still runs has started too, so a page can still follow it and stop it.
        running = (record["steps"].get(step) or {}).get("status") == "running"
        if skipped.get(step):
            state, reason = "skipped", skipped[step]
        elif state == "current" and not frontier_open and not running:
            state, reason = "locked", "earlier_step"
        elif step == "copy_knowledge_bases" and state != "done" and unreadable_here:
            state, reason = "blocked", "pgvector_env_missing"
        steps.append({"id": step, "state": state, "reason": reason})
        frontier_open = frontier_open and state in {"done", "skipped"}
    return steps


def _needs(instance: dict[str, Any]) -> tuple[list[str], dict[str, str | None]]:
    """The parts of a destination this instance has to name, and why each step it has no use for is skipped."""
    files = instance["files"]
    needed = _needed_destinations(instance)
    # Skipped always wins, even before a step ships.
    skipped = {
        "connect_target": None if needed else "nothing_to_connect",
        "copy_database": "already_postgresql" if instance["database"]["type"] == "postgresql" else None,
        "copy_knowledge_bases": None if instance["knowledge_bases"]["local"] else "no_local_knowledge_bases",
        "copy_files": "files_in_s3" if files["storage"] == "s3" else None if files["local"] else "no_local_files",
    }
    return needed, skipped


def _unreadable_here(instance: dict[str, Any]) -> bool:
    """Whether this instance could not open its knowledge bases once they are copied.

    On PostgreSQL it keeps serving from its database, and it reads a knowledge base in pgvector only from the
    store its own environment names. The copy writes to that store, so without one there is nowhere to copy to.
    """
    return instance["database"]["type"] == "postgresql" and not postgres_env_configured()


async def _still_writing(admin: User) -> dict[str, Any] | None:
    """What still writes now that no new change is let in: the refusal to answer with, or None.

    A refusal says what the admin can act on. Jobs and listeners are read from the database, which
    every worker shares. Changes are what this worker let in before the pause, and so can name.
    """
    # The changes that were let in before the pause end first. Only then is it known what writes
    # without a request: a job that one of those changes queued is in the table by now, and the job
    # of a run that ended with its request is no longer live. Looking at the table first would refuse
    # every pause that comes while a request runs a flow, which on a busy instance is every pause.
    waited_for = None if await drained(_DRAIN_SECONDS) else under_way()
    if refusal := await _jobs_and_listeners(admin):
        # A change that outlasted the wait is a long one, such as an upload, and is told with them.
        # The task a job runs in is left out: the job says what it is, and who can cancel it.
        still = waited_for["changes"] if waited_for else []
        return {**refusal, "changes": [change for change in still if change["kind"] != "task"]}
    if waited_for:
        return {"code": "requests_active", "jobs": [], "listeners": [], **waited_for}
    return None


async def _jobs_and_listeners(admin: User) -> dict[str, Any] | None:
    """The refusal for what writes without a request and is known to every worker, or None."""
    async with session_scope() as session:
        jobs, listeners = await active_jobs(session, admin.id), await live_listeners(session)
    return {"code": "jobs_active", "jobs": jobs, "listeners": listeners} if jobs or listeners else None


async def _hung_up(request: Request) -> None:
    """Return once the caller of this request is gone.

    request.is_disconnected() is not used: on a real server it still answered False here after the caller had gone.
    """
    while (await request.receive())["type"] != "http.disconnect":
        pass


async def _end(listener: asyncio.Task) -> None:
    """End the task that listens for the caller, so that it does not outlive the request.

    It is asked until it ends: under the app's middleware a task group can take one cancel() for its own.
    """
    while not listener.done():
        listener.cancel()
        await asyncio.sleep(0)


def _lift(pausing: dict[str, Any]) -> None:
    """Take out a pause that still waited, unless another request has since finished it or taken it out."""

    def lift(record: dict[str, Any]) -> bool:
        if record.get("pausing") != pausing:
            return False
        del record["pausing"]
        return True

    _save(lift)


def _connect_step(record: dict[str, Any], needed: list[str]) -> tuple[str, str | None]:
    """Where connecting stands. It is done once every part this instance needs was saved and passed its test."""
    saved = record.get("destinations") or {}
    # A part that was saved and failed decides first, so its reason is not lost behind one that is still missing.
    failed = [saved["results"][part]["code"] for part in needed if part in saved and not saved["results"][part]["ok"]]
    if failed:
        return "blocked", failed[0]
    return ("done", None) if all(part in saved for part in needed) else ("current", None)


def _secret_key_step(record: dict[str, Any]) -> tuple[str, str | None]:
    answer = record.get("secret_key") or {}
    if answer.get("verified_at"):
        return "done", None
    return ("blocked", "fingerprint_mismatch") if answer.get("mismatch_at") else ("current", None)


def _pause_step(record: dict[str, Any], blocking: list[str]) -> tuple[str, str | None]:
    """Where the pause stands. It is done once a check that started during it has passed."""
    if not record.get("pause"):
        return "current", None
    check = record["steps"].get("check_source") or {}
    # The page starts that check. One from before the pause says nothing about what the instance held when it stopped.
    if check.get("status") != "done" or not _during_pause(record, check["started_at"]):
        return "blocked", "recheck_pending"
    return ("blocked", "recheck_failed") if blocking else ("done", None)


def _copy_step(record: dict[str, Any], step_id: str) -> tuple[str, str | None]:
    """Where a copy stands. It is done once a run that the pause that is on now let in copied everything."""
    run = record["steps"].get(step_id)
    pause = record.get("pause")
    # A test run copies nothing, and a copy that an earlier pause let in lacks whatever changed since.
    if not run or run["dry_run"] or run["status"] == "running" or not pause or run.get("pause") != pause["frozen_at"]:
        return "current", None
    # The database copy writes every row of the destination again, and with them what the copies after it
    # changed there: where each knowledge base is kept, and how chat history names its attachments.
    database = record["steps"].get("copy_database") or run
    if datetime.fromisoformat(database["started_at"]) > datetime.fromisoformat(run["started_at"]):
        return "current", None
    # A copy that went somewhere else is not a copy to where the data goes now.
    if run.get("destination") != _destination(record, step_id):
        return "blocked", "destination_changed"
    code = blocking_code(step_id, run, record.get("decisions", []))
    return ("blocked", code) if code else ("done", None)


def _check_step(record: dict[str, Any]) -> tuple[str, str | None]:
    """Where the check of the copy stands. It is done once its report matches, or the admin accepted what differs."""
    check = _counting_check(record)
    # No check of what the copies left, one that still runs, or one that ended without a report.
    if not check or not check["report"]:
        return "current", None
    if check["report"]["ok"] or check.get("confirmed_at"):
        return "done", None
    return "blocked", "differences"


def _counting_check(record: dict[str, Any]) -> dict[str, Any] | None:
    """The check of the copy that counts: one that read the destination as the copies left it.

    It read the parts of the destination that are saved, in the pause that is on. A copy that starts
    after it takes it off the record, because a copy writes to the destination again.
    """
    check = record["steps"].get(CHECK_STEP)
    if not check:
        return None
    reads = _check_reads(record, check["needed"])
    return (
        check
        if reads["pause"] and (check["pause"], check["destination"]) == (reads["pause"], reads["destination"])
        else None
    )


def _start_step(record: dict[str, Any]) -> tuple[str, str | None]:
    """Where the start stands. It is done once the admin confirmed it in the pause that is on, which ends the move."""
    return ("done", None) if _started(record) else ("current", None)


def _started(record: dict[str, Any]) -> dict[str, Any] | None:
    """The start of the new instance, when the admin confirmed one in the pause that is on.

    A start that an earlier pause saw belongs to a move that was given up.
    """
    started = record["steps"].get("start_target")
    pause = record.get("pause")
    return started if started and pause and started["pause"] == pause["frozen_at"] else None


def _start_settings(instance: dict[str, Any], record: dict[str, Any]) -> list[dict[str, Any]]:
    """The settings the new instance starts with, from what the record and this server say. No secret is in them."""
    saved = record.get("destinations") or {}
    on_postgresql = instance["database"]["type"] == "postgresql"
    # An instance already on PostgreSQL keeps its database, and the new instance runs on it.
    database = instance["database"]["location"] if on_postgresql else (saved.get("database") or {}).get("location")
    files = saved.get("files")
    if instance["files"]["storage"] == "s3":
        # Its files are in a bucket already, and the new instance reads them there. A bucket that an earlier
        # move saved stays in the record, and no copy of this move wrote to it.
        endpoint = os.environ.get("AWS_ENDPOINT_URL")
        files = {
            "bucket": instance["files"]["bucket"],
            "prefix": instance["files"]["prefix"],
            # An endpoint in any other shape can hold a user, a password or a token.
            "endpoint_url": endpoint if endpoint and _PLAIN_ENDPOINT.fullmatch(endpoint) else None,
        }
    # Knowledge bases that were copied are in the destination database. Any other one in pgvector is in
    # the store this server's own variable names, and the new instance reads it there. A destination that an
    # earlier move saved for them stays in the record: it counts while this move copies them, as the check
    # of the copy read them, or when the server has no store of its own.
    own_store = os.environ.get("PGVECTOR_CONNECTION_STRING")
    needed = (_counting_check(record) or {}).get("needed") or _needed_destinations(instance)
    copied = "vectors" in saved and not on_postgresql and ("vectors" in needed or not own_store)
    vectors = database if copied else own_store and location(own_store)
    settings_service = get_settings_service()
    auth = settings_service.auth_settings
    return start_settings(
        database=database,
        files=files,
        vectors=vectors,
        auto_login=auth.AUTO_LOGIN,
        superuser=auth.SUPERUSER,
        source_env=dict(os.environ),
        opensearch_variables=instance["knowledge_bases"].get("environment_variables", []),
        # A blank value is unset, and RS256 and RS512 ignore it, as the keyring decides.
        token_signing_key=has_token_signing_key(settings_service),
        legacy_mode=auth.SECRET_KEY_MODE == "legacy",  # pragma: allowlist secret  # noqa: S105
    )


def _destination_secrets_available(destination: dict[str, Any]) -> bool:
    """Whether this worker still holds the secrets of the saved destination, without exposing them."""
    held = _secrets.get("for") or {}
    return all(
        name in _secrets and held.get(part) == saved
        for part, saved in destination.items()
        if (name := {"database": "database_url", "files": "files"}.get(part))
    )


def _destination(record: dict[str, Any], step_id: str) -> dict[str, Any]:
    """Where the record says a copy writes, without how the test of each part went or who saved it."""
    saved = record.get("destinations", {})
    return {part: saved[part] for part in _WRITES_TO[step_id] if part in saved}


def _during_pause(record: dict[str, Any], moment: str | None) -> bool:
    """Whether this moment falls in the pause that is on now. What an earlier pause saw no longer counts."""
    pause = record.get("pause")
    return bool(pause and moment) and datetime.fromisoformat(moment) > datetime.fromisoformat(pause["frozen_at"])


def _require_unlocked(state: dict[str, Any], step_id: str) -> None:
    """Refuse to act on a step that still waits for an earlier one, or that this instance has no use for."""
    step = next(step for step in state["steps"] if step["id"] == step_id)
    if step["state"] in {"locked", "skipped"}:
        raise HTTPException(status_code=409, detail={"code": step["state"], "reason": step["reason"]})


def _require_not_started(record: dict[str, Any]) -> None:
    """Refuse to change a move whose new instance was started.

    The move is over then: the new instance runs on what was checked, and the steps before the start
    say what that was. The one way on from there is back, by turning changes back on.
    """
    if _started(record):
        raise HTTPException(status_code=409, detail={"code": "new_instance_started"})


def _require_reached_now(state: dict[str, Any], record: dict[str, Any], step_id: str) -> None:
    """Refuse to act on a step that waits, is skipped or stands behind an open one, on the record as it is now.

    The state was worked out before this request waited on the database, and another request may have
    saved since: a copy that was let in, changes that were turned back on. Nothing is awaited between
    this look and the save that follows it.
    """
    now = {"steps": _steps(state["instance"], record, _blocking_findings(record))}
    _require_unlocked(now, step_id)
    _require_reached(now, step_id)


def _require_reached(state: dict[str, Any], step_id: str) -> None:
    """Refuse to run a step while one before it is neither done nor skipped, whatever the step says of itself.

    A step that has run keeps saying where it stands when an earlier one opens again.
    """
    ids = [step["id"] for step in state["steps"]]
    if any(step["state"] not in {"done", "skipped"} for step in state["steps"][: ids.index(step_id)]):
        raise HTTPException(status_code=409, detail={"code": "locked", "reason": "earlier_step"})


def _failing_checks(record: dict[str, Any]) -> dict[str, dict[str, Any]]:
    report = (record["steps"].get("check_source") or {}).get("report") or {"checks": []}
    return {check["name"]: check for check in report["checks"] if check["status"] == "fail"}


def _blocking_findings(record: dict[str, Any]) -> list[str]:
    # Older acceptances did not record the problems, so require the admin to accept them again.
    accepted = {
        (finding["name"], finding["summary"], tuple(finding["problems"]))
        for finding in record["accepted_findings"]
        if "problems" in finding
    }
    return [
        name
        for name, check in _failing_checks(record).items()
        if (name, check["summary"], tuple(check.get("problems", []))) not in accepted
    ]


def _record_path() -> Path:
    return Path(get_settings_service().settings.config_dir) / "migrations" / "migration.json"


class _RecordChangedError(HTTPException):
    """Another worker saved the record after this request read it. What that worker saved stands."""

    def __init__(self) -> None:
        super().__init__(status_code=409, detail={"code": "record_changed"})


def _read_record() -> dict[str, Any]:
    path = _record_path()
    if not path.exists():
        return {"target": {}, "steps": {}, "accepted_findings": []}
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=500, detail={"code": "record_unreadable", "path": str(path)}) from exc


def _write_record(record: dict[str, Any]) -> None:
    """Save the record, unless another worker saved it after this request read it.

    A request reads the record, changes it and saves it. Two workers that do so at the same moment each
    hold what they read, and the save that comes second would undo the first: a copy that starts would put
    back a pause that was just ended. So every save counts the record's generation up, and a save of a
    record that is behind is refused. The caller looks again at what is there, or answers 409.
    """
    path = _record_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _alone_with(path):
        if _read_record().get("generation", 0) != record.get("generation", 0):
            raise _RecordChangedError
        record["generation"] = record.get("generation", 0) + 1
        # Named per process, so two workers writing at once never share a temp file.
        partial = path.with_suffix(f".{os.getpid()}.partial")
        partial.write_text(json.dumps(record, indent=2))
        partial.replace(path)


@contextlib.contextmanager
def _alone_with(path: Path) -> Iterator[None]:
    """Keep other workers from saving the record while one look at its generation and one save happen."""
    if fcntl is None:
        # ponytail: with no flock, two workers can still save between each other's look and save. Use
        # msvcrt.locking if Langflow runs several workers on Windows.
        yield
        return
    # ponytail: a blocking lock on the event loop, held for one small read and one rename.
    descriptor = os.open(path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def _save(change: Callable[[dict[str, Any]], bool | None]) -> dict[str, Any]:
    """Make a change to the record as it is now and save it, and return the record.

    The change is made again, on what is there by then, when another worker saved the record in between.
    A change that answers False has nothing to save. This is for a save that must not be lost or refused:
    the end of a pause, the outcome of a run, the last look before a copy counts.
    """
    for _ in range(_SAVE_TRIES):
        record = _read_record()
        if change(record) is False:
            return record
        try:
            _write_record(record)
        except _RecordChangedError:
            continue
        return record
    raise _RecordChangedError


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
