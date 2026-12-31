"""Fail-closed, offline audit and atomic database rewrapping.

The completion receipt covers the database only. Operators activate the new
root in every process before restarting; no root key is written by this module.
"""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
import warnings
from dataclasses import dataclass, field
from datetime import datetime, timezone
from importlib.metadata import entry_points
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol
from uuid import uuid4

from cryptography.exceptions import InvalidTag
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import MetaData, Table, inspect, select, update
from sqlalchemy.exc import SAWarning

from langflow.services.auth.keyring import secret_key_id
from langflow.services.auth.mcp_encryption import MCP_SECRET_CONFIG_MAPS, _argv_secret_positions
from langflow.services.secrets.crypto import (
    ENCRYPTION_FORMATS,
    decrypt_sso_secret_with_keys,
    decrypt_with_keys,
    encrypt_sso_secret_with_key,
    encrypt_with_key,
    ensure_valid_key,
    receipt_fingerprint,
)
from langflow.services.secrets.formats import (
    SSO_AES_256_GCM,
    V2_PREFIX,
    UnknownKeyIdError,
    looks_like_ciphertext,
    value_format,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from sqlalchemy.engine import Connection, Engine


MAX_INSTANCE_UID_LENGTH = 128


@dataclass(frozen=True)
class SecretLocation:
    """A trusted schema location supplied by Langflow or an installed participant.

    The ``fernet`` codec reads a value in either credential format, a Fernet token or an ``lf:v2:`` value.
    """

    table: str
    primary_key: str
    column: str
    codec: str = "fernet"
    json_path: tuple[str | int, ...] = ()
    allow_plaintext: bool = False
    selector: str = "direct"


LOCATIONS = (
    SecretLocation("user", "id", "store_api_key", allow_plaintext=True),
    SecretLocation("variable", "id", "value", selector="credential"),
    SecretLocation("folder", "id", "auth_settings", selector="folder"),
    SecretLocation("apikey", "id", "api_key", allow_plaintext=True),
    SecretLocation("deployment_provider_account", "id", "api_key", allow_plaintext=True),
    SecretLocation("connection_secret", "connection_id", "encrypted_payload"),
    SecretLocation("connection_oauth", "connection_id", "encrypted_verifier"),
    SecretLocation("trigger", "id", "signing_secret_encrypted"),
    SecretLocation("trigger_cleanup", "id", "encrypted_credential"),
    SecretLocation("job", "job_id", "job_metadata", selector="job"),
    SecretLocation("mcp_server", "id", "config", allow_plaintext=True, selector="mcp"),
    SecretLocation("sso_config", "id", "client_secret_encrypted", codec="sso"),
)


@dataclass(frozen=True)
class Finding:
    """Safe diagnostic: schema identifiers and row ID, never data or exceptions."""

    table: str
    row_id: str
    column: str
    reason: str


@dataclass
class AuditReport:
    encrypted: int = 0
    failures: list[Finding] = field(default_factory=list)
    plaintext: list[Finding] = field(default_factory=list)
    rotation_id: str | None = None
    active_key_id: str | None = None
    by_key: dict[str, int] = field(default_factory=dict)
    under_fallback: int = 0
    # Readable values by format name: aes-256-gcm, fernet, or sso-aes-256-gcm.
    by_format: dict[str, int] = field(default_factory=dict)
    # lf:v2: values that name a key ID no given key has, by that ID. They are also unreadable.
    missing_key_ids: dict[str, int] = field(default_factory=dict)


def off_format(report: AuditReport, encryption_format: str) -> int:
    """Count readable values in the other of ``aes-256-gcm`` and ``fernet``. SSO values never count."""
    if encryption_format not in ENCRYPTION_FORMATS:
        msg = f"The encryption format must be {' or '.join(ENCRYPTION_FORMATS)}."
        raise ValueError(msg)
    return sum(report.by_format.get(other, 0) for other in ENCRYPTION_FORMATS if other != encryption_format)


class RotationError(RuntimeError):
    def __init__(self, message: str, report: AuditReport | None = None) -> None:
        super().__init__(message)
        self.report = report


class RotationParticipant(Protocol):
    """Installed integrations extend the inventory and join its transaction.

    ``preflight`` must positively finish any external-state invalidation or
    raise. Such invalidation is intentionally not rolled back (users retry
    pending logins); a failure never commits the database or its receipt.
    ``prepare`` updates database metadata such as SSO revision counters only.
    Neither method may log secrets or call the runtime auth service.

    An optional ``supports_online_reencrypt: bool`` class attribute opts in to
    ``langflow secrets reencrypt``, which runs while Langflow serves. That command
    refuses every participant without it set to true. It reads and writes only
    the participant's ``locations`` and never calls ``preflight`` or ``prepare``,
    so a participant sets it only when compare-and-swap writes to those locations
    are safe while its own code keeps writing.
    """

    def locations(self, conn: Connection) -> Iterable[SecretLocation]: ...

    def preflight(self) -> None: ...

    def prepare(self, conn: Connection) -> None: ...


def load_participants() -> tuple[RotationParticipant, ...]:
    """Load explicit offline hooks, without starting any runtime services."""
    try:
        return tuple(entry.load()() for entry in entry_points(group="langflow.secret_rotation"))
    except Exception:  # noqa: BLE001 - sanitize driver and plugin errors that can contain secrets
        msg = "An installed secret rotation participant could not load."
        raise RotationError(msg) from None


def _locations(conn: Connection, participants: Iterable[RotationParticipant]) -> tuple[SecretLocation, ...]:
    locations = (*LOCATIONS, *(location for participant in participants for location in participant.locations(conn)))
    supplied = {location.table for location in locations}
    enterprise_tables = {"sso_connection_revision", "variable_transfer"}
    if (set(inspect(conn).get_table_names()) & enterprise_tables) - supplied:
        msg = "Enterprise secret storage is present; install its matching rotation participant before proceeding."
        raise RotationError(msg)
    return locations


def _paths(location: SecretLocation, value: Any) -> list[tuple[str | int, ...]]:
    if location.selector == "folder":
        return [(key,) for key in ("oauth_client_secret", "api_key") if value.get(key)]
    if location.selector == "mcp":
        paths: list[tuple[str | int, ...]] = []
        for map_name in MCP_SECRET_CONFIG_MAPS:
            values = value.get(map_name)
            if isinstance(values, dict):
                paths.extend((map_name, key) for key, item in values.items() if item)
        paths.extend(("args", index) for index in _argv_secret_positions(value.get("args")))
        return paths
    if location.selector == "job":
        if not value.get("request_overrides"):
            return []
        if value.get("request_overrides_format") != "fernet-json-v1":
            msg = "Unsupported request override format"
            raise ValueError(msg)
        return [("request_overrides",)]
    if location.json_path:
        try:
            _get(value, location.json_path)
        except KeyError:
            return []
    return [location.json_path]


def _get(value: Any, path: tuple[str | int, ...]) -> Any:
    for key in path:
        value = value[key]
    return value


def _set(value: Any, path: tuple[str | int, ...], replacement: str) -> Any:
    if not path:
        return replacement
    parent = _get(value, path[:-1])
    parent[path[-1]] = replacement
    return value


# Errors that mark a stored value unreadable rather than failing the whole scan.
_UNREADABLE = (InvalidToken, InvalidTag, ValueError, TypeError, KeyError, IndexError, AttributeError)


class _NotEncryptedError(TypeError):
    """A value was stored without encryption in a location that never supported that. No key is missing."""


def _structured(location: SecretLocation) -> bool:
    return location.selector in {"folder", "mcp", "job"} or bool(location.json_path)


def _decode(location: SecretLocation, stored: Any) -> Any:
    """Parse a nonempty stored value as the inventory reads it. ``None`` means nothing to read."""
    return json.loads(stored) if _structured(location) and isinstance(stored, str) else copy.deepcopy(stored)


def _encode(location: SecretLocation, stored: Any, value: Any) -> Any:
    """Prepare a changed value for the column ``stored`` was read from."""
    # Reflection preserves real JSON/JSONB bindings. Text-backed
    # fixtures and historic SQLite schemas require explicit JSON.
    return json.dumps(value) if _structured(location) and isinstance(stored, str) else value


class _Opened(NamedTuple):
    path: tuple[str | int, ...]
    plaintext: str
    key_index: int | None  # None: supported legacy plaintext, stored as is
    encryption_format: str | None  # None for legacy plaintext


def _open_path(
    location: SecretLocation, value: Any, path: tuple[str | int, ...], keys: Sequence[str]
) -> _Opened | None:
    """Open the one secret at ``path``. ``None`` means the path holds nothing.

    Raises an ``_UNREADABLE`` error when it is malformed or no key opens it, so callers can go on to the row's
    other paths.
    """
    encrypted = _get(value, path)
    if encrypted is None or encrypted == "":
        return None
    if not isinstance(encrypted, str):
        msg = "Invalid secret value type"
        raise TypeError(msg)
    if location.codec == "fernet" and not looks_like_ciphertext(encrypted):
        msg = "Expected ciphertext"
        # A damaged value keeps its prefix, so only a value with neither prefix is plaintext.
        if encrypted.startswith(("gAAAA", V2_PREFIX)):
            raise TypeError(msg)
        if not location.allow_plaintext:
            raise _NotEncryptedError(msg)
        return _Opened(path, encrypted, None, None)
    if location.codec == "sso":
        plaintext, opened_by = decrypt_sso_secret_with_keys(encrypted, keys)
        encryption_format = SSO_AES_256_GCM
    elif location.codec == "fernet":
        plaintext, opened_by = decrypt_with_keys(encrypted, keys)
        encryption_format = value_format(encrypted)
    else:
        msg = "Unsupported codec"
        raise ValueError(msg)
    return _Opened(path, plaintext, opened_by, encryption_format)


def _encrypt_as(location: SecretLocation, plaintext: str, key: str, encryption_format: str) -> str:
    """Encrypt under ``key``: an SSO value always as an SSO envelope, any other value in ``encryption_format``."""
    if location.codec == "sso":
        return encrypt_sso_secret_with_key(plaintext, key)
    return encrypt_with_key(plaintext, key, encryption_format)


def _reflect_present(conn: Connection, locations: Iterable[SecretLocation]) -> list[tuple[Table, SecretLocation]]:
    """Reflect the table behind each location that exists, in order, and skip locations whose table is absent.

    Raises ``RotationError`` when a present table lacks the location's column or primary key.
    """
    metadata = MetaData()
    available = set(inspect(conn).get_table_names())
    present: list[tuple[Table, SecretLocation]] = []
    for location in locations:
        if location.table not in available:
            continue
        with warnings.catch_warnings():
            # SQLite cannot reflect an expression index such as ``ix_user_username_lower``. Secret columns never
            # need it, so drop only that warning and let every other reflection warning through.
            warnings.filterwarnings(
                "ignore", message="Skipped unsupported reflection of expression-based index", category=SAWarning
            )
            table = Table(location.table, metadata, autoload_with=conn, extend_existing=True)
        if location.column not in table.c or location.primary_key not in table.c:
            msg = "A secret storage table is missing an expected column."
            raise RotationError(msg)
        present.append((table, location))
    return present


def _scan(
    conn: Connection,
    keys: Sequence[str],
    locations: Iterable[SecretLocation],
    *,
    new_key: str | None = None,
    encryption_format: str | None = None,
) -> AuditReport:
    """Open every stored value with ``keys`` and count it, by key and by format.

    With ``new_key``, rewrite each row whose values all open: each value under ``new_key``
    in ``encryption_format``, or in the format it is in when that is None.
    """
    report = AuditReport()
    key_ids = [secret_key_id(key) for key in keys]
    for table, location in _reflect_present(conn, locations):
        statement = select(table.c[location.primary_key], table.c[location.column])
        if location.selector == "credential":
            statement = statement.where(table.c.type == "Credential")
        for row_id, stored in conn.execute(statement):
            if stored is None or stored == "":
                # A connection secret row always holds a payload. An empty one cannot be read by its owner.
                if location.table == "connection_secret" and location.column == "encrypted_payload":
                    report.failures.append(Finding(location.table, str(row_id), location.column, "unreadable_secret"))
                continue
            safe = {"table": location.table, "row_id": str(row_id), "column": location.column}
            try:
                value = _decode(location, stored)
                if value is None:
                    continue
                paths = _paths(location, value)
            except _UNREADABLE:
                report.failures.append(Finding(**safe, reason="unreadable_secret"))
                continue
            # Count every value on its own, so one unreadable value never hides another under a fallback key.
            unreadable = unencrypted = changed = False
            for path in paths:
                try:
                    opened = _open_path(location, value, path, keys)
                    if opened is None:
                        continue
                    if opened.key_index is None or opened.encryption_format is None:
                        # Preserve supported legacy plaintext; report it separately.
                        report.plaintext.append(Finding(**safe, reason="legacy_plaintext"))
                        continue
                    key_id = key_ids[opened.key_index]
                    report.encrypted += 1
                    report.by_key[key_id] = report.by_key.get(key_id, 0) + 1
                    report.by_format[opened.encryption_format] = report.by_format.get(opened.encryption_format, 0) + 1
                    if new_key is not None:
                        target = encryption_format or opened.encryption_format
                        value = _set(value, path, _encrypt_as(location, opened.plaintext, new_key, target))
                        changed = True
                except UnknownKeyIdError as exc:
                    # The ID tells an operator which retired key a restored backup needs. IDs are not secret.
                    report.missing_key_ids[exc.key_id] = report.missing_key_ids.get(exc.key_id, 0) + 1
                    unreadable = True
                except _NotEncryptedError:
                    unencrypted = True
                except _UNREADABLE:
                    unreadable = True
            if unreadable or unencrypted:
                # One finding per row; a row holding a value that fails is never rewritten.
                reason = "unreadable_secret" if unreadable else "not_encrypted"
                report.failures.append(Finding(**safe, reason=reason))
            elif changed:
                conn.execute(
                    update(table)
                    .where(table.c[location.primary_key] == row_id)
                    .values({location.column: _encode(location, stored, value)})
                )
    return report


def audit(
    conn: Connection,
    key: str,
    *,
    fallbacks: Sequence[str] = (),
    participants: Iterable[RotationParticipant] = (),
) -> AuditReport:
    """Read every stored secret directly; never print or mutate values.

    Values open under ``key`` or any of ``fallbacks``. The report counts them by key ID.
    """
    report = _scan(conn, (key, *fallbacks), _locations(conn, participants))
    report.active_key_id = secret_key_id(key)
    report.under_fallback = sum(count for key_id, count in report.by_key.items() if key_id != report.active_key_id)
    return report


def rewrap(
    conn: Connection,
    old_key: str,
    new_key: str,
    *,
    participants: Iterable[RotationParticipant] = (),
    encryption_format: str | None = None,
) -> AuditReport:
    """Reuse the complete inventory inside a caller-owned locked transaction.

    Values are written in ``encryption_format``, or each in its own format when that is None.
    SSO client secrets always keep their envelope.
    """
    participants = tuple(participants)
    locations = _locations(conn, participants)
    report = _scan(conn, (old_key,), locations)
    if report.failures:
        msg = "Secret audit failed; no database changes were committed."
        raise RotationError(msg, report)
    migrated = _scan(conn, (old_key,), locations, new_key=new_key, encryption_format=encryption_format)
    if migrated.failures:
        msg = "Secret rewrapping failed; no database changes were committed."
        raise RotationError(msg, migrated)
    for participant in participants:
        participant.prepare(conn)
    verified = _scan(conn, (new_key,), locations)
    if verified.failures or verified.encrypted != report.encrypted:
        msg = "Complete post-rotation verification failed; no database changes were committed."
        raise RotationError(msg, verified)
    return report


def verify_backup(engine: Engine, backup_file: Path, expected_sha256: str) -> str:
    """Check the operator's backup artifact against its independently recorded digest."""
    try:
        path = backup_file.resolve(strict=True)
        if not path.is_file() or path.stat().st_size == 0:
            raise ValueError
        if (
            engine.dialect.name == "sqlite"
            and engine.url.database
            and Path(engine.url.database).exists()
            and path.samefile(engine.url.database)
        ):
            raise ValueError
        digest = hashlib.sha256()
        with path.open("rb") as backup:
            for chunk in iter(lambda: backup.read(1024 * 1024), b""):
                digest.update(chunk)
        actual = digest.hexdigest()
        if not hmac.compare_digest(actual, expected_sha256.lower()):
            raise ValueError
    except (OSError, ValueError):
        msg = "A nonempty backup file and its matching SHA-256 digest are required."
        raise RotationError(msg) from None
    else:
        return actual


def _lock(conn: Connection, locations: Iterable[SecretLocation]) -> None:
    if conn.dialect.name == "sqlite":
        conn.exec_driver_sql("BEGIN IMMEDIATE")
    elif conn.dialect.name == "postgresql":
        existing = set(inspect(conn).get_table_names())
        tables = sorted(({location.table for location in locations} | {"secret_rotation"}) & existing)
        quoted = ", ".join(conn.dialect.identifier_preparer.quote(table) for table in tables)
        conn.exec_driver_sql(f"LOCK TABLE {quoted} IN ACCESS EXCLUSIVE MODE NOWAIT")
    else:
        msg = "Offline rotation supports SQLite and PostgreSQL only."
        raise RotationError(msg)


def rotate(
    *,
    engine: Engine,
    old_key: str,
    new_key: str,
    backup_file: Path,
    backup_sha256: str,
    writers_stopped: bool,
    participants: Iterable[RotationParticipant] = (),
    instance_uid: str | None = None,
    encryption_format: str | None = None,
) -> AuditReport:
    """Rotate and verify all database ciphertext, committing a receipt last.

    Without ``encryption_format`` each value keeps the format it is in.
    """
    if encryption_format is not None and encryption_format not in ENCRYPTION_FORMATS:
        msg = f"The encryption format must be {' or '.join(ENCRYPTION_FORMATS)}."
        raise RotationError(msg)
    if instance_uid is not None and (not instance_uid.strip() or len(instance_uid) > MAX_INSTANCE_UID_LENGTH):
        msg = "Instance UID must be nonempty and at most 128 characters."
        raise RotationError(msg)
    if not writers_stopped:
        msg = "Stop all web processes, workers, and listeners and attest with --writers-stopped."
        raise RotationError(msg)
    if not old_key or not new_key or old_key == new_key:
        msg = "Distinct nonempty old and new keys are required."
        raise RotationError(msg)
    try:
        Fernet(ensure_valid_key(new_key))
    except ValueError:
        msg = "The new key is not a usable Fernet root key."
        raise RotationError(msg) from None
    backup_digest = verify_backup(engine, backup_file, backup_sha256)
    participants = tuple(participants)
    try:
        with engine.connect() as conn:
            locations = _locations(conn, participants)
            _lock(conn, locations)
            if not inspect(conn).has_table("secret_rotation"):
                msg = "Apply the secret rotation schema migration before rotating."
                raise RotationError(msg)
            # Audit before external invalidation. External transient state cannot
            # share a database transaction, so any failure leaves no receipt.
            before = _scan(conn, (old_key,), locations)
            if before.failures:
                msg = "Secret audit failed; no database changes were committed."
                raise RotationError(msg, before)
            for participant in participants:
                participant.preflight()
            report = rewrap(conn, old_key, new_key, participants=participants, encryption_format=encryption_format)
            receipt = Table("secret_rotation", MetaData(), autoload_with=conn)
            rotation_id = str(uuid4())
            conn.execute(
                receipt.insert().values(
                    id=rotation_id,
                    instance_uid=instance_uid,
                    old_fingerprint=receipt_fingerprint(old_key),
                    new_fingerprint=receipt_fingerprint(new_key),
                    backup_sha256=backup_digest,
                    rotated_values=report.encrypted,
                    completed_at=datetime.now(timezone.utc),
                )
            )
            conn.commit()
            report.rotation_id = rotation_id
            return report
    except RotationError:
        raise
    except Exception:  # noqa: BLE001 - sanitize driver and plugin errors that can contain secrets
        # Driver and plugin exceptions can include bound values or credentials.
        msg = "Rotation failed; no success receipt was confirmed. Keep writers stopped and inspect safely."
        raise RotationError(msg) from None
