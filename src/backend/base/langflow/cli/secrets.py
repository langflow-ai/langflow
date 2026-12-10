"""Secrets commands; key material is accepted only through named env vars."""

import json
import os
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Annotated

import typer
from sqlalchemy import create_engine

from langflow.services.auth.keyring import KeyringError, check_secret_fallbacks, parse_secret_fallbacks, secret_key_id
from langflow.services.secrets.crypto import receipt_fingerprint
from langflow.services.secrets.online import reencrypt
from langflow.services.secrets.rotation import AuditReport, RotationError, audit, load_participants, rotate
from langflow.services.secrets.sessions import sign_out_all

secrets_app = typer.Typer(
    no_args_is_help=True,
    pretty_exceptions_show_locals=False,
    help="Audit, rotate, and re-encrypt root-encrypted secrets. Only rotate requires Langflow to be stopped.",
)


def _env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        msg = "A required environment variable is unset or empty."
        raise RotationError(msg)
    return value


def _check_expected_key_id(key: str, expected: str | None) -> None:
    """Refuse to touch the database unless the active key has the ID the operator expects."""
    if expected is not None and secret_key_id(key) != expected:
        msg = f"The key in the --key-env variable has ID {secret_key_id(key)}, not the expected {expected}."
        raise RotationError(msg)


def _check_expected_fallback_key_ids(fallbacks: Sequence[str], expected: Sequence[str] | None) -> None:
    """Refuse to touch the database unless the fallback keys have exactly the IDs the operator expects.

    Order does not matter. IDs are not secret, so the refusal names both sets.
    """
    if not expected:
        return
    actual = {secret_key_id(key) for key in fallbacks}
    if actual != set(expected):
        msg = (
            f"The keys in the --fallback-keys-env variable have IDs {', '.join(sorted(actual)) or 'none'}, "
            f"not the expected {', '.join(sorted(set(expected)))}."
        )
        raise RotationError(msg)


def _fallback_keys(key: str, fallback_keys_env: str, *, required: bool = False) -> tuple[str, ...]:
    """Read the fallback list and refuse an unusable entry, named by position only.

    Gate commands pass ``required``: with no fallback key, every value under the old key would
    look unreadable rather than under a fallback, and the gate would pass when it should not.
    """
    fallbacks = parse_secret_fallbacks(os.environ.get(fallback_keys_env) or "")
    if required and not fallbacks:
        msg = f"There is no fallback key to check stored values against: {fallback_keys_env} is unset or lists no key."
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
        bool, typer.Option(help="Exit 1 only while any value is still opened by a fallback key.")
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
) -> None:
    """Report counts and table/row IDs; never return secret values."""
    if require_active and not expect_active_key_id:
        msg = "--require-active needs --expect-active-key-id."
        raise typer.BadParameter(msg)
    if require_active and not expect_fallback_key_id:
        msg = "--require-active needs --expect-fallback-key-id, once for each fallback key."
        raise typer.BadParameter(msg)
    engine = None
    try:
        key = _env(key_env)
        _check_expected_key_id(key, expect_active_key_id)
        fallbacks = _fallback_keys(key, fallback_keys_env, required=require_active)
        _check_expected_fallback_key_ids(fallbacks, expect_fallback_key_id)
        engine = create_engine(_env(database_url_env), hide_parameters=True)
        participants = load_participants()
        with engine.connect() as conn:
            report = audit(conn, key, fallbacks=fallbacks, participants=participants)
        typer.echo(json.dumps(_report_payload(report, key_report=bool(fallbacks) or require_active)))
        if (report.under_fallback > 0) if require_active else bool(report.failures):
            raise typer.Exit(1)
    except RotationError as exc:
        _failure(exc)
    except typer.Exit:
        raise
    except Exception:  # noqa: BLE001 - sanitize driver and plugin errors that can contain secrets
        _failure(RotationError("Secret audit failed. Check the database configuration and schema."))
    finally:
        if engine is not None:
            engine.dispose()


@secrets_app.command("reencrypt")
def reencrypt_command(
    *,
    expect_active_key_id: Annotated[str, typer.Option(help="Refuse to run unless the key in --key-env has this ID.")],
    expect_fallback_key_id: Annotated[
        list[str],
        typer.Option(
            help="Repeat once per fallback key. Refuse to run unless the keys in --fallback-keys-env have "
            "exactly these IDs, in any order."
        ),
    ],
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
) -> None:
    """Move values under fallback keys to the active key while Langflow serves; exit 0 once none remain."""
    engine = None
    try:
        key = _env(key_env)
        _check_expected_key_id(key, expect_active_key_id)
        fallbacks = _fallback_keys(key, fallback_keys_env, required=True)
        _check_expected_fallback_key_ids(fallbacks, expect_fallback_key_id)
        participants = load_participants()
        engine = create_engine(_env(database_url_env), hide_parameters=True)
        report = reencrypt(
            engine=engine,
            active_key=key,
            fallback_keys=fallbacks,
            participants=participants,
            batch_size=batch_size,
        )
        typer.echo(json.dumps({"reencrypt": asdict(report)}))
        # Every value is checked on its own, so a value under a fallback key counts even beside an unreadable one.
        # Unreadable values are listed but do not fail the run: removing a fallback cannot make them less readable.
        if report.audit.under_fallback > 0:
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
    finally:
        if engine is not None:
            engine.dispose()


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
) -> None:
    """Atomically rewrap and verify all values; activate the new root before restarting."""
    engine = None
    try:
        if receipt_file is not None and (not instance_uid or receipt_file.exists()):
            msg = "A receipt file requires an instance UID and a path that does not exist."
            raise RotationError(msg)
        old_key, new_key = _env(old_key_env), _env(new_key_env)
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
                    "sessions": "HS256 sessions must log in again after activation",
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
