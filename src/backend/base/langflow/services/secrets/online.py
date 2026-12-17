"""Re-encrypt stored values while Langflow keeps serving and writing.

A run moves every value a fallback key opens to the active key and converts every
credential to the target format, in one write per row. Each row is read outside any
write transaction and written back in its own short transaction with a compare-and-swap,
so a value an app process changed after the read is never overwritten, and a run that
fails partway keeps every row it already wrote. Whole passes repeat until one changes
and misses nothing.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NamedTuple

from cryptography.fernet import Fernet
from sqlalchemy import JSON, Table, Text, cast, select, update

from langflow.services.secrets.crypto import ENCRYPTION_FORMATS, ensure_valid_key
from langflow.services.secrets.rotation import (
    _UNREADABLE,
    AuditReport,
    RotationError,
    RotationParticipant,
    SecretLocation,
    _decode,
    _encode,
    _encrypt_as,
    _locations,
    _open_path,
    _paths,
    _reflect_present,
    _scan,
    _set,
    audit,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from sqlalchemy.engine import Engine


@dataclass
class ReencryptReport:
    passes: int
    reencrypted: int  # values rewritten: moved to the active key, converted to the target format, or both
    misses: int  # rows an app process changed between the read and the write
    encryption_format: str  # the target format, aes-256-gcm or fernet
    audit: AuditReport


class _PassResult(NamedTuple):
    reencrypted: int
    misses: int


def _replacement(
    location: SecretLocation, as_text: str, keys: Sequence[str], *, json_column: bool, encryption_format: str
) -> tuple[Any, int]:
    """Return the value to write for one row and how many of its values change, or ``(None, 0)`` to leave it.

    A value changes when a fallback key opens it, or when it is in a ``fernet``-codec location and not in
    ``encryption_format``. It is written under the active key in that format; an SSO client secret keeps its
    envelope, so only its key matters. Each value is handled on its own. Values already right, legacy
    plaintext, and values no key opens keep their stored text; the final audit lists rows holding the last.
    A row whose stored text cannot be parsed is left whole.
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
        # None: the path is empty. A key index of None marks legacy plaintext, which stays as it is.
        if opened is None or opened.key_index is None:
            continue
        # Index 0 is the active key.
        wrong_format = location.codec == "fernet" and opened.encryption_format != encryption_format
        if opened.key_index != 0 or wrong_format:
            stale.append(opened)
    if not stale:
        return None, 0
    for opened in stale:
        value = _set(value, opened.path, _encrypt_as(location, opened.plaintext, keys[0], encryption_format))
    return _encode(location, stored, value), len(stale)


def _reencrypt_location(
    engine: Engine,
    table: Table,
    location: SecretLocation,
    keys: Sequence[str],
    batch_size: int,
    encryption_format: str,
) -> _PassResult:
    """Page through one location by primary key, reading outside any write transaction.

    Each changed row is written in its own short transaction, so no lock outlives one row's write.
    """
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
        for row_id, as_text in rows:
            if as_text is None or as_text == "":
                continue
            replacement, moved = _replacement(
                location, as_text, keys, json_column=json_column, encryption_format=encryption_format
            )
            if not moved:
                continue
            change = update(table).where(primary_key == row_id, cast(column, Text) == as_text)
            if location.selector == "credential":
                # A concurrent edit can change the selector without changing the value.
                change = change.where(table.c.type == "Credential")
            with engine.begin() as conn:
                result = conn.execute(change.values({location.column: replacement}))
            if result.rowcount:
                reencrypted += moved
            else:
                misses += 1
        if len(rows) < batch_size:
            break
    return _PassResult(reencrypted, misses)


def _run_pass(
    engine: Engine,
    keys: Sequence[str],
    locations: Sequence[SecretLocation],
    batch_size: int,
    encryption_format: str,
) -> _PassResult:
    """Make one full pass over every location, skipping tables absent from the database."""
    with engine.connect() as conn:
        present = _reflect_present(conn, locations)
    reencrypted = misses = 0
    for table, location in present:
        result = _reencrypt_location(engine, table, location, keys, batch_size, encryption_format)
        reencrypted += result.reencrypted
        misses += result.misses
    return _PassResult(reencrypted, misses)


def _refuse_missing_key_ids(report: AuditReport) -> None:
    """Raise ``RotationError`` when a stored ``lf:v2:`` value names a key ID that no given key has.

    Such a value most often means this shell's key string differs from the processes' (Fernet tolerates
    some differences, ``lf:v2:`` none), and a run from it would rewrite every value it can open under a key
    ID the processes lack. The message names key IDs only.
    """
    if not report.missing_key_ids:
        return
    msg = (
        f"Stored values name key IDs that neither the active key nor a fallback key in this shell has: "
        f"{', '.join(sorted(report.missing_key_ids))}. Nothing was written. Either this shell's key string is "
        "not identical to the running processes' (compare the key IDs in their startup lines), or those values "
        "need a retired key, listed as a fallback key. To leave those values as they are and go on, as after "
        "restoring a backup whose retired key is gone, run again with --allow-missing-key-ids."
    )
    raise RotationError(msg, report)


def reencrypt(
    *,
    engine: Engine,
    active_key: str,
    fallback_keys: Sequence[str],
    encryption_format: str,
    participants: Iterable[RotationParticipant] = (),
    batch_size: int = 200,
    max_passes: int = 3,
    allow_missing_key_ids: bool = False,
) -> ReencryptReport:
    """Move every value a key opens to the active key and every credential to ``encryption_format``, then audit.

    ``fallback_keys`` may be empty, for a run that only converts the format. SSO client
    secrets keep their envelope. Refuses a format other than ``aes-256-gcm`` and ``fernet``,
    and any participant that does not set ``supports_online_reencrypt``, before reading or
    writing anything. Never calls a participant's offline hooks.

    Before its first write, it reads every value and refuses when an ``lf:v2:`` value names a key ID
    that no given key has, unless ``allow_missing_key_ids`` is set. Then such values are left alone
    and reported in the audit's ``missing_key_ids``.
    """
    if encryption_format not in ENCRYPTION_FORMATS:
        msg = f"The encryption format must be {' or '.join(ENCRYPTION_FORMATS)}."
        raise RotationError(msg)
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
            if not allow_missing_key_ids:
                # A read-only scan of every value, finished before the first write.
                _refuse_missing_key_ids(_scan(conn, keys, locations))
        passes = reencrypted = misses = 0
        while passes < max_passes:
            moved, missed = _run_pass(engine, keys, locations, batch_size, encryption_format)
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
        msg = "Secret re-encryption failed. Check the database configuration and schema. Re-running it is safe."
        raise RotationError(msg) from None
    return ReencryptReport(
        passes=passes,
        reencrypted=reencrypted,
        misses=misses,
        encryption_format=encryption_format,
        audit=report,
    )
