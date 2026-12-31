"""Secrets commands; key material is accepted only through named env vars."""

import json
import os
import re
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import asdict
from enum import Enum
from pathlib import Path
from typing import Annotated

import typer
from sqlalchemy import Engine, create_engine, inspect, make_url

from langflow.services.auth.keyring import (
    KeyringError,
    check_secret_fallbacks,
    is_token_signing_key_set,
    parse_secret_fallbacks,
    secret_key_id,
)
from langflow.services.database.revision import sqlite_database_target
from langflow.services.secrets.crypto import receipt_fingerprint
from langflow.services.secrets.online import reencrypt
from langflow.services.secrets.rotation import AuditReport, RotationError, audit, load_participants, off_format, rotate
from langflow.services.secrets.sessions import sign_out_all

secrets_app = typer.Typer(
    no_args_is_help=True,
    pretty_exceptions_show_locals=False,
    help="Audit, rotate, and re-encrypt root-encrypted secrets. Only rotate requires Langflow to be stopped.",
)


class EncryptionFormat(str, Enum):
    """A format the commands write stored credentials in. SSO client secrets keep their own envelope."""

    AES_256_GCM = "aes-256-gcm"
    FERNET = "fernet"


def _env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        msg = "A required environment variable is unset or empty."
        raise RotationError(msg)
    return value


@contextmanager
def _rotation_database(database_url_env: str, *, read_only: bool) -> Generator[Engine, None, None]:
    """Open an existing database and check the core schema before an audit or online rewrite."""
    url = make_url(_env(database_url_env))
    target = sqlite_database_target(url)
    if target is not None:
        if target.in_memory or not target.database:
            msg = "The SQLite URL must name an existing Langflow database file."
            raise RotationError(msg)
        # SQLite's default mode creates a new file on a typo. Preserve an explicitly read-only URI.
        mode = "ro" if read_only or url.query.get("mode") == "ro" else "rw"
        url = url.set(database=Path(target.database).absolute().as_uri()).update_query_dict(
            {"uri": "true", "mode": mode}
        )

    engine = create_engine(url, hide_parameters=True)
    try:
        # The scanner skips absent optional tables. A missing core schema must never count as zero secrets.
        if not {"user", "variable"}.issubset(inspect(engine).get_table_names()):
            msg = "Missing core Langflow tables. Check the database URL and schema."
            raise RotationError(msg)
        yield engine
    finally:
        engine.dispose()


def _validate_key_id(value: str) -> None:
    # An operator may have pasted the key itself. Never echo an unrecognized argument.
    if not re.fullmatch(r"[0-9a-f]{16}", value):
        msg = "Expected a 16-character lowercase hexadecimal key ID from the startup log."
        raise RotationError(msg)


def _check_expected_key_id(key: str, expected: str | None) -> None:
    """Refuse to touch the database unless the active key has the ID the operator expects."""
    if expected is None:
        return
    _validate_key_id(expected)
    if secret_key_id(key) != expected:
        msg = f"The key in the --key-env variable has ID {secret_key_id(key)}, not the expected {expected}."
        raise RotationError(msg)


def _check_expected_fallback_key_ids(fallbacks: Sequence[str], expected: Sequence[str] | None) -> None:
    """Refuse to touch the database unless the fallback keys have exactly the IDs the operator expects.

    Order does not matter. IDs are not secret, so the refusal names both sets.
    """
    if not expected:
        return
    for key_id in expected:
        _validate_key_id(key_id)
    actual = {secret_key_id(key) for key in fallbacks}
    if actual != set(expected):
        msg = (
            f"The keys in the --fallback-keys-env variable have IDs {', '.join(sorted(actual)) or 'none'}, "
            f"not the expected {', '.join(sorted(set(expected)))}."
        )
        raise RotationError(msg)


def _fallback_keys(
    key: str, fallback_keys_env: str, *, required: bool = False, forbidden: bool = False
) -> tuple[str, ...]:
    """Read the fallback list and refuse an unusable entry, named by position only.

    Retirement checks require the fallback keys to identify values that still depend on them.
    ``reencrypt --no-fallback-keys`` passes ``forbidden``: the operator expects no rotation in
    progress, so any listed key means the command runs with another configuration than theirs.
    """
    fallbacks = parse_secret_fallbacks(os.environ.get(fallback_keys_env) or "")
    if required and not fallbacks:
        msg = f"There is no fallback key to check stored values against: {fallback_keys_env} is unset or lists no key."
        raise RotationError(msg)
    if forbidden and fallbacks:
        msg = f"--no-fallback-keys was given, but {fallback_keys_env} lists a fallback key."
        raise RotationError(msg)
    try:
        check_secret_fallbacks(key, fallbacks)
    except KeyringError as exc:
        raise RotationError(str(exc)) from None
    return fallbacks


# Reported by `audit` only when fallback keys or --require-active are in play, so other output is unchanged.
_KEY_REPORT_FIELDS = ("active_key_id", "by_key", "under_fallback")


def _report_payload(report: AuditReport, *, key_report: bool = False) -> dict:
    payload = asdict(report)
    if not key_report:
        for name in _KEY_REPORT_FIELDS:
            del payload[name]
    return payload


def _failure(exc: RotationError) -> None:
    payload: dict = {"error": str(exc)}
    if exc.report is not None:
        payload["report"] = _report_payload(exc.report)
    typer.echo(json.dumps(payload))
    raise typer.Exit(1)


@secrets_app.command("key-id")
def key_id_command(
    key_env: Annotated[
        str, typer.Option(help="Name of the environment variable containing the key.")
    ] = "LANGFLOW_SECRET_KEY",
) -> None:
    """Print the non-secret ID of a key, as the startup log names it."""
    try:
        typer.echo(json.dumps({"key_id": secret_key_id(_env(key_env))}))
    except RotationError as exc:
        _failure(exc)


@secrets_app.command("audit")
def audit_command(
    *,
    key_env: Annotated[
        str, typer.Option(help="Name of the environment variable containing the current key.")
    ] = "LANGFLOW_SECRET_KEY",
    database_url_env: Annotated[
        str, typer.Option(help="Name of the environment variable containing a synchronous database URL.")
    ] = "LANGFLOW_MIGRATION_TARGET_URL",
    fallback_keys_env: Annotated[
        str, typer.Option(help="Name of the environment variable containing comma-separated fallback keys.")
    ] = "LANGFLOW_SECRET_KEY_FALLBACKS",
    require_active: Annotated[
        bool,
        typer.Option(
            help="Exit 1 if any stored secret is unreadable or still needs a fallback key. "
            "With --require-format, both rules must pass."
        ),
    ] = False,
    expect_active_key_id: Annotated[
        str | None, typer.Option(help="Refuse to run unless the key in --key-env has this ID.")
    ] = None,
    expect_fallback_key_id: Annotated[
        list[str] | None,
        typer.Option(
            help="Repeat once per fallback key. Refuse to run unless the keys in --fallback-keys-env have "
            "exactly these IDs, in any order."
        ),
    ] = None,
    require_format: Annotated[
        EncryptionFormat | None,
        typer.Option(
            help="Also exit 1 while any value is in the other of aes-256-gcm and fernet. SSO client secrets "
            "never count. With --require-active, both rules must pass."
        ),
    ] = None,
) -> None:
    """Report counts and table/row IDs; never return secret values."""
    if require_active and not expect_active_key_id:
        msg = "--require-active needs --expect-active-key-id."
        raise typer.BadParameter(msg)
    if require_active and not expect_fallback_key_id:
        msg = "--require-active needs --expect-fallback-key-id, once for each fallback key."
        raise typer.BadParameter(msg)
    try:
        key = _env(key_env)
        _check_expected_key_id(key, expect_active_key_id)
        fallbacks = _fallback_keys(key, fallback_keys_env, required=require_active)
        _check_expected_fallback_key_ids(fallbacks, expect_fallback_key_id)
        participants = load_participants()
        with _rotation_database(database_url_env, read_only=True) as engine, engine.connect() as conn:
            report = audit(conn, key, fallbacks=fallbacks, participants=participants)
        typer.echo(json.dumps(_report_payload(report, key_report=bool(fallbacks) or require_active)))
        failed = bool(report.failures) or (require_active and report.under_fallback > 0)
        if failed or (require_format is not None and off_format(report, require_format.value) > 0):
            raise typer.Exit(1)
    except RotationError as exc:
        _failure(exc)
    except typer.Exit:
        raise
    except Exception:  # noqa: BLE001 - sanitize driver and plugin errors that can contain secrets
        _failure(RotationError("Secret audit failed. Check the database configuration and schema."))


@secrets_app.command("reencrypt")
def reencrypt_command(
    *,
    expect_active_key_id: Annotated[str, typer.Option(help="Refuse to run unless the key in --key-env has this ID.")],
    encryption_format: Annotated[
        EncryptionFormat,
        typer.Option(help="The format to write every stored credential in. Required; never read from the environment."),
    ],
    expect_fallback_key_id: Annotated[
        list[str] | None,
        typer.Option(
            help="Repeat once per fallback key. Refuse to run unless the keys in --fallback-keys-env have "
            "exactly these IDs, in any order. Give this or --no-fallback-keys."
        ),
    ] = None,
    no_fallback_keys: Annotated[
        bool,
        typer.Option(
            "--no-fallback-keys",
            help="Convert the format only, with no rotation in progress. Refuse to run if --fallback-keys-env "
            "lists a key. Give this or --expect-fallback-key-id.",
        ),
    ] = False,
    key_env: Annotated[
        str, typer.Option(help="Name of the environment variable containing the active key.")
    ] = "LANGFLOW_SECRET_KEY",
    fallback_keys_env: Annotated[
        str, typer.Option(help="Name of the environment variable containing comma-separated fallback keys.")
    ] = "LANGFLOW_SECRET_KEY_FALLBACKS",
    database_url_env: Annotated[
        str, typer.Option(help="Name of the environment variable containing a synchronous database URL.")
    ] = "LANGFLOW_MIGRATION_TARGET_URL",
    batch_size: Annotated[
        int, typer.Option(min=1, help="Rows read per batch. Each changed row is written in its own short transaction.")
    ] = 200,
    allow_missing_key_ids: Annotated[
        bool,
        typer.Option(
            "--allow-missing-key-ids",
            help="Go on when stored values name a key ID that no key in this shell has, leaving them as they are "
            "and listing them in missing_key_ids. Without it, the command refuses before writing anything. Never "
            "read from the environment.",
        ),
    ] = False,
) -> None:
    """Move values to the active key and the target format while Langflow serves; exit 0 once all are there."""
    if no_fallback_keys == bool(expect_fallback_key_id):
        msg = "Give --expect-fallback-key-id once for each fallback key, or --no-fallback-keys, but not both."
        raise typer.BadParameter(msg)
    target = encryption_format.value
    try:
        key = _env(key_env)
        _check_expected_key_id(key, expect_active_key_id)
        fallbacks = _fallback_keys(key, fallback_keys_env, required=not no_fallback_keys, forbidden=no_fallback_keys)
        _check_expected_fallback_key_ids(fallbacks, expect_fallback_key_id)
        participants = load_participants()
        with _rotation_database(database_url_env, read_only=False) as engine:
            report = reencrypt(
                engine=engine,
                active_key=key,
                fallback_keys=fallbacks,
                encryption_format=target,
                participants=participants,
                batch_size=batch_size,
                allow_missing_key_ids=allow_missing_key_ids,
            )
        typer.echo(json.dumps({"reencrypt": asdict(report)}))
        # A partial recovery may still move readable values, but it cannot certify retirement.
        if report.audit.failures or report.audit.under_fallback > 0 or off_format(report.audit, target) > 0:
            raise typer.Exit(1)
    except RotationError as exc:
        _failure(exc)
    except typer.Exit:
        raise
    except Exception:  # noqa: BLE001 - sanitize driver and plugin errors that can contain secrets
        _failure(
            RotationError(
                "Secret re-encryption failed. Check the database configuration and schema. Re-running it is safe."
            )
        )


@secrets_app.command("sign-out-all")
def sign_out_all_command(
    *,
    database_url_env: Annotated[
        str, typer.Option(help="Name of the environment variable containing a synchronous database URL.")
    ] = "LANGFLOW_MIGRATION_TARGET_URL",
) -> None:
    """End every native session at once: give each user a new session version. API keys are not affected."""
    engine = None
    try:
        engine = create_engine(_env(database_url_env), hide_parameters=True)
        typer.echo(json.dumps({"users_signed_out": sign_out_all(engine)}))
    except RotationError as exc:
        _failure(exc)
    except Exception:  # noqa: BLE001 - sanitize driver errors that can contain secrets
        _failure(RotationError("Sign-out failed. Check the database configuration and schema."))
    finally:
        if engine is not None:
            engine.dispose()


def _rotate_sessions_note() -> str:
    """Say whether a new secret key ends sessions, from this shell's token settings.

    It does only when the secret key signs tokens: HS256 with no token-signing key, as the keyring decides.
    """
    signing_key = os.environ.get("LANGFLOW_TOKEN_SIGNING_KEY") or ""
    algorithm = os.environ.get("LANGFLOW_ALGORITHM") or "HS256"
    if is_token_signing_key_set(signing_key, algorithm):
        return "Sessions continue after activation: LANGFLOW_TOKEN_SIGNING_KEY signs tokens, not the secret key."
    return "HS256 sessions must log in again after activation"


@secrets_app.command("rotate")
def rotate_command(
    *,
    old_key_env: Annotated[str, typer.Option(help="Name of the environment variable containing the old key.")],
    new_key_env: Annotated[str, typer.Option(help="Name of the environment variable containing the new key.")],
    backup_file: Annotated[Path, typer.Option(help="Local database backup artifact.")],
    backup_sha256: Annotated[str, typer.Option(help="Independently recorded SHA-256 of that backup.")],
    instance_uid: Annotated[
        str | None, typer.Option(help="Target instance UID for an operator migration receipt.")
    ] = None,
    receipt_file: Annotated[
        Path | None, typer.Option(help="Write the successful operator receipt to a new local file.")
    ] = None,
    writers_stopped: Annotated[
        bool, typer.Option(help="Attest all web processes, workers, and listeners are stopped.")
    ] = False,
    database_url_env: Annotated[
        str, typer.Option(help="Name of the environment variable containing a synchronous database URL.")
    ] = "LANGFLOW_MIGRATION_TARGET_URL",
    encryption_format: Annotated[
        EncryptionFormat | None,
        typer.Option(help="Write every stored credential in this format. Without it, each keeps the format it has."),
    ] = None,
) -> None:
    """Atomically rewrap and verify all values; activate the new root before restarting."""
    engine = None
    try:
        if receipt_file is not None and (not instance_uid or receipt_file.exists()):
            msg = "A receipt file requires an instance UID and a path that does not exist."
            raise RotationError(msg)
        old_key, new_key = _env(old_key_env), _env(new_key_env)
        sessions = _rotate_sessions_note()
        engine = create_engine(_env(database_url_env), hide_parameters=True)
        report = rotate(
            engine=engine,
            old_key=old_key,
            new_key=new_key,
            backup_file=backup_file,
            backup_sha256=backup_sha256,
            writers_stopped=writers_stopped,
            participants=load_participants(),
            instance_uid=instance_uid,
            encryption_format=encryption_format.value if encryption_format is not None else None,
        )
        receipt = {
            "schema_version": 1,
            "instance_uid": instance_uid,
            "previous_key_fingerprint": receipt_fingerprint(old_key),
            "key_fingerprint": receipt_fingerprint(new_key),
            "status": "completed",
            "rotation_id": report.rotation_id,
        }
        if receipt_file is not None:
            try:
                with receipt_file.open("x", encoding="utf-8") as output:
                    json.dump(receipt, output)
            except OSError:
                typer.echo(
                    json.dumps(
                        {
                            "receipt": receipt,
                            "error": "Database rotation committed, but writing the receipt file failed.",
                        }
                    )
                )
                raise typer.Exit(1) from None
        typer.echo(
            json.dumps(
                {
                    "receipt": receipt if instance_uid else None,
                    "database_rotation": _report_payload(report),
                    "key_activation": "required",
                    "sessions": sessions,
                }
            )
        )
    except RotationError as exc:
        _failure(exc)
    except typer.Exit:
        raise
    except Exception:  # noqa: BLE001 - sanitize driver and plugin errors that can contain secrets
        _failure(RotationError("Rotation failed. Keep writers stopped and inspect the completion receipt safely."))
    finally:
        if engine is not None:
            engine.dispose()
