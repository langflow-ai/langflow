"""Re-encrypt values held under fallback keys while Langflow keeps serving and writing.

Each row is read outside any write transaction and written back with a
compare-and-swap, so a value an app process changed after the read is never
overwritten. Whole passes repeat until one changes and misses nothing.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NamedTuple

from cryptography.fernet import Fernet
from sqlalchemy import JSON, MetaData, Table, Text, cast, inspect, select, update

from langflow.services.secrets.crypto import encrypt_sso_secret_with_key, encrypt_with_key, ensure_valid_key
from langflow.services.secrets.rotation import (
    _UNREADABLE,
    AuditReport,
    RotationError,
    RotationParticipant,
    SecretLocation,
    _decode,
    _encode,
    _locations,
    _open_path,
    _paths,
    _set,
    audit,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from sqlalchemy.engine import Engine


@dataclass
class ReencryptReport:
    passes: int
    reencrypted: int  # values moved to the active key
    misses: int  # rows an app process changed between the read and the write
    audit: AuditReport


class _PassResult(NamedTuple):
    reencrypted: int
    misses: int


def _replacement(location: SecretLocation, as_text: str, keys: Sequence[str], *, json_column: bool) -> tuple[Any, int]:
    """Return the value to write for one row and how many of its values move, or ``(None, 0)`` to leave it.

    Each value is handled on its own. Values already under the active key, legacy
    plaintext, and values no key opens keep their stored text; the final audit
    lists rows holding the last. A row whose stored text cannot be parsed is left whole.
    """
    try:
        # Read the text as the audit's reflected column would return it.
        stored = json.loads(as_text) if json_column else as_text
        value = _decode(location, stored)
        if value is None:
            return None, 0
        paths = _paths(location, value)
    except _UNREADABLE:
        return None, 0
    stale = []
    for path in paths:
        try:
            opened = _open_path(location, value, path, keys)
        except _UNREADABLE:
            continue
        # Index 0 is the active key; None marks legacy plaintext.
        if opened is not None and opened.key_index not in (None, 0):
            stale.append(opened)
    if not stale:
        return None, 0
    encrypt = encrypt_sso_secret_with_key if location.codec == "sso" else encrypt_with_key
    for opened in stale:
        value = _set(value, opened.path, encrypt(opened.plaintext, keys[0]))
    return _encode(location, stored, value), len(stale)


def _reencrypt_location(
    engine: Engine, table: Table, location: SecretLocation, keys: Sequence[str], batch_size: int
) -> _PassResult:
    """Page through one location by primary key; read outside, then write each page in one short transaction."""
    primary_key = table.c[location.primary_key]
    column = table.c[location.column]
    json_column = isinstance(column.type, JSON)
    reencrypted = misses = 0
    last = None
    while True:
        statement = select(primary_key, cast(column, Text)).order_by(primary_key).limit(batch_size)
        if location.selector == "credential":
            statement = statement.where(table.c.type == "Credential")
        if last is not None:
            statement = statement.where(primary_key > last)
        with engine.connect() as conn:
            rows = conn.execute(statement).all()
        if not rows:
            break
        last = rows[-1][0]
        writes = []
        for row_id, as_text in rows:
            if as_text is None or as_text == "":
                continue
            replacement, moved = _replacement(location, as_text, keys, json_column=json_column)
            if moved:
                writes.append((row_id, as_text, replacement, moved))
        if writes:
            with engine.begin() as conn:
                for row_id, as_text, replacement, moved in writes:
                    result = conn.execute(
                        update(table)
                        .where(primary_key == row_id, cast(column, Text) == as_text)
                        .values({location.column: replacement})
                    )
                    if result.rowcount:
                        reencrypted += moved
                    else:
                        misses += 1
        if len(rows) < batch_size:
            break
    return _PassResult(reencrypted, misses)


def _run_pass(engine: Engine, keys: Sequence[str], locations: Sequence[SecretLocation], batch_size: int) -> _PassResult:
    """Make one full pass over every location, skipping tables absent from the database."""
    metadata = MetaData()
    present: list[tuple[Table, SecretLocation]] = []
    with engine.connect() as conn:
        available = set(inspect(conn).get_table_names())
        for location in locations:
            if location.table not in available:
                continue
            table = Table(location.table, metadata, autoload_with=conn, extend_existing=True)
            if location.column not in table.c or location.primary_key not in table.c:
                msg = "A secret storage table is missing an expected column."
                raise RotationError(msg)
            present.append((table, location))
    reencrypted = misses = 0
    for table, location in present:
        result = _reencrypt_location(engine, table, location, keys, batch_size)
        reencrypted += result.reencrypted
        misses += result.misses
    return _PassResult(reencrypted, misses)


def reencrypt(
    *,
    engine: Engine,
    active_key: str,
    fallback_keys: Sequence[str],
    participants: Iterable[RotationParticipant] = (),
    batch_size: int = 200,
    max_passes: int = 3,
) -> ReencryptReport:
    """Move every value a fallback key opens to the active key, then audit by key.

    Refuses any participant that does not set ``supports_online_reencrypt``, before
    reading or writing anything. Never calls a participant's offline hooks.
    """
    participants = tuple(participants)
    if not all(getattr(participant, "supports_online_reencrypt", False) for participant in participants):
        msg = "An installed secret rotation participant does not support online re-encryption."
        raise RotationError(msg)
    if batch_size < 1 or max_passes < 1:
        msg = "The batch size and the pass limit must be at least 1."
        raise RotationError(msg)
    try:
        Fernet(ensure_valid_key(active_key))
    except ValueError:
        msg = "The active key is not a usable Fernet root key."
        raise RotationError(msg) from None
    keys = (active_key, *fallback_keys)
    try:
        with engine.connect() as conn:
            locations = _locations(conn, participants)
        passes = reencrypted = misses = 0
        while passes < max_passes:
            moved, missed = _run_pass(engine, keys, locations, batch_size)
            passes += 1
            reencrypted += moved
            misses += missed
            if not moved and not missed:
                break
        with engine.connect() as conn:
            report = audit(conn, active_key, fallbacks=fallback_keys, participants=participants)
    except RotationError:
        raise
    except Exception:  # noqa: BLE001 - sanitize driver and plugin errors that can contain secrets
        msg = "Secret re-encryption failed. Check the database configuration and schema."
        raise RotationError(msg) from None
    return ReencryptReport(passes=passes, reencrypted=reencrypted, misses=misses, audit=report)
