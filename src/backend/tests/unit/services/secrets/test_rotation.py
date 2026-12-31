"""Offline rotation must preserve every encrypted location or roll back everything."""

import base64
import hashlib
import json

import pytest
from cryptography.fernet import Fernet, InvalidToken
from langflow.services.auth.keyring import secret_key_id
from langflow.services.secrets import formats
from langflow.services.secrets.crypto import (
    SSO_ENVELOPE_HEADER,
    decrypt_sso_secret_with_key,
    decrypt_with_key,
    decrypt_with_keys,
    encrypt_with_key,
    migrate_mcp_config,
    migrate_value,
    receipt_fingerprint,
)
from langflow.services.secrets.formats import AES_256_GCM, FERNET, SSO_AES_256_GCM, UnknownKeyIdError
from langflow.services.secrets.rotation import LOCATIONS, AuditReport, RotationError, _scan, audit, off_format, rotate
from sqlalchemy import text

# Unpadded base64url long enough to hold a nonce and a tag.
PAYLOAD = base64.urlsafe_b64encode(bytes(40)).rstrip(b"=").decode()


@pytest.fixture
def keys():
    return Fernet.generate_key().decode(), Fernet.generate_key().decode()


@pytest.fixture
def database(tmp_path, keys, seeded_engine):
    engine = seeded_engine(tmp_path, keys[0])
    backup = tmp_path / "backup.db"
    backup.write_bytes((tmp_path / "live.db").read_bytes())
    return engine, backup


def rotation_options(database):
    engine, backup = database
    return {
        "engine": engine,
        "backup_file": backup,
        "backup_sha256": hashlib.sha256(backup.read_bytes()).hexdigest(),
        "writers_stopped": True,
    }


def test_audit_is_complete_read_only_and_never_returns_values(database, keys):
    engine, _ = database
    with engine.connect() as conn:
        before = conn.execute(text("SELECT value FROM variable")).fetchall()
        report = audit(conn, keys[0])
        assert report.encrypted == 13
        assert report.failures == []
        assert [(item.table, item.row_id) for item in report.plaintext] == [("mcp_server", "mcp")]
        assert "legacy-plaintext" not in repr(report)
        assert "private-" not in repr(report)
        assert before == conn.execute(text("SELECT value FROM variable")).fetchall()


def test_audit_counts_values_by_key(database, keys):
    engine, _ = database
    old, new = keys
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE variable SET value = :value WHERE id = '0'"),
            {"value": encrypt_with_key("private-0", new)},
        )
    with engine.connect() as conn:
        report = audit(conn, new, fallbacks=(old,))
    assert report.active_key_id == secret_key_id(new)
    assert report.by_key[secret_key_id(new)] == 1
    assert report.by_key[secret_key_id(old)] == report.encrypted - 1
    assert report.under_fallback == report.encrypted - 1
    assert report.failures == []


def test_audit_without_fallbacks_keeps_previous_counts(database, keys):
    engine, _ = database
    with engine.connect() as conn:
        report = audit(conn, keys[0])
    assert report.encrypted == 13
    assert report.failures == []
    assert report.active_key_id == secret_key_id(keys[0])
    assert report.by_key == {secret_key_id(keys[0]): 13}
    assert report.under_fallback == 0


def mixed_mcp_row(engine, fallback, *, unreadable_first):
    """Store one MCP value under ``fallback`` and one under a key nobody holds, in the given order."""
    token = encrypt_with_key("private-mcp", fallback)
    other = encrypt_with_key("private-other", Fernet.generate_key().decode())
    env = {"OTHER": other, "TOKEN": token} if unreadable_first else {"TOKEN": token, "OTHER": other}
    config = json.dumps({"env": env, "headers": {"Authorization": "legacy-plaintext"}})
    with engine.begin() as conn:
        conn.execute(text("UPDATE mcp_server SET config = :value"), {"value": config})
    return config


@pytest.mark.parametrize("unreadable_first", [False, True], ids=["fallback-value-first", "unreadable-value-first"])
def test_audit_counts_each_value_beside_an_unreadable_one(database, keys, unreadable_first):
    engine, _ = database
    active, fallback = keys
    mixed_mcp_row(engine, fallback, unreadable_first=unreadable_first)
    with engine.connect() as conn:
        report = audit(conn, active, fallbacks=(fallback,))
    assert report.under_fallback == 1
    assert report.by_key == {secret_key_id(active): 12, secret_key_id(fallback): 1}
    assert report.encrypted == 13
    assert [(item.table, item.row_id, item.reason) for item in report.failures] == [
        ("mcp_server", "mcp", "unreadable_secret")
    ]
    assert [(item.table, item.row_id) for item in report.plaintext] == [("mcp_server", "mcp")]


@pytest.mark.parametrize("unreadable_first", [False, True], ids=["fallback-value-first", "unreadable-value-first"])
def test_rewrap_scan_never_writes_a_row_with_an_unreadable_value(database, keys, unreadable_first):
    engine, _ = database
    old, new = keys
    config = mixed_mcp_row(engine, old, unreadable_first=unreadable_first)
    with engine.connect() as conn:
        report = _scan(conn, (old,), LOCATIONS, new_key=new)
        assert [(item.table, item.row_id) for item in report.failures] == [("mcp_server", "mcp")]
        assert conn.execute(text("SELECT config FROM mcp_server")).scalar_one() == config
        rewrapped = conn.execute(text("SELECT value FROM variable WHERE id = '0'")).scalar_one()
        assert decrypt_with_key(rewrapped, new) == "private-0"


def test_rotation_rewraps_all_rows_and_records_only_database_completion(database, keys):
    old, new = keys
    report = rotate(old_key=old, new_key=new, **rotation_options(database))
    assert report.encrypted == 13
    with database[0].connect() as conn:
        assert audit(conn, new).failures == []
        assert len(audit(conn, old).failures) == 13
        assert conn.execute(text("SELECT count(*) FROM secret_rotation")).scalar_one() == 1
        for row in conn.execute(text("SELECT value FROM variable")):
            assert decrypt_with_key(row[0], new).startswith("private-")
            with pytest.raises(InvalidToken):
                decrypt_with_key(row[0], old)
        assert json.loads(conn.execute(text("SELECT job_metadata FROM job")).scalar_one())["preserve"] == 1


def test_receipt_fingerprint_cannot_decrypt_short_root_ciphertext(database, keys):
    new_key = "short-new-root"
    # Fernet values, so the fingerprint is tried as the Fernet key it must not be.
    rotate(old_key=keys[0], new_key=new_key, encryption_format=FERNET, **rotation_options(database))
    with database[0].connect() as conn:
        fingerprint = conn.execute(text("SELECT new_fingerprint FROM secret_rotation")).scalar_one()
        ciphertext = conn.execute(text("SELECT value FROM variable WHERE id='0'")).scalar_one()
    exposed_key = base64.urlsafe_b64encode(bytes.fromhex(fingerprint))
    with pytest.raises(InvalidToken):
        Fernet(exposed_key).decrypt(ciphertext.encode())


def test_failure_after_first_three_rows_rolls_back_everything_without_marker(database, keys):
    engine, _ = database
    with engine.begin() as conn:
        conn.execute(text("UPDATE variable SET value='broken-private-ciphertext' WHERE id='7'"))
        before = conn.execute(text("SELECT value FROM variable ORDER BY id")).fetchall()
    with pytest.raises(RotationError) as exc:
        rotate(old_key=keys[0], new_key=keys[1], **rotation_options(database))
    assert "broken-private-ciphertext" not in str(exc.value)
    assert "private-" not in repr(exc.value.report)
    assert exc.value.report.failures[0].row_id == "7"
    with engine.connect() as conn:
        assert before == conn.execute(text("SELECT value FROM variable ORDER BY id")).fetchall()
        assert conn.execute(text("SELECT count(*) FROM secret_rotation")).scalar_one() == 0


@pytest.mark.parametrize(("option", "value"), [("writers_stopped", False), ("backup_sha256", "0" * 64)])
def test_rotation_requires_stopped_writers_and_verified_backup(database, keys, option, value):
    options = rotation_options(database)
    options[option] = value
    with pytest.raises(RotationError):
        rotate(old_key=keys[0], new_key=keys[1], **options)
    with database[0].connect() as conn:
        assert audit(conn, keys[0]).failures == []
        assert conn.execute(text("SELECT count(*) FROM secret_rotation")).scalar_one() == 0


def test_unknown_job_override_format_is_a_failure(database, keys):
    with database[0].begin() as conn:
        conn.execute(
            text("UPDATE job SET job_metadata=:value"),
            {"value": json.dumps({"request_overrides": "private-raw", "request_overrides_format": "unknown"})},
        )
        report = audit(conn, keys[0])
        assert [(item.table, item.row_id) for item in report.failures] == [("job", "job")]
        assert "private-raw" not in repr(report)


def test_malformed_ciphertext_cannot_silently_become_legacy_plaintext(database, keys):
    with database[0].begin() as conn:
        conn.execute(
            text("UPDATE mcp_server SET config=:value"), {"value": json.dumps({"env": {"TOKEN": "gAAAA-truncated"}})}
        )
        report = audit(conn, keys[0])
        assert [(item.table, item.row_id) for item in report.failures] == [("mcp_server", "mcp")]


def test_participant_failure_rolls_back_rewrap_and_has_no_receipt(database, keys):
    class Participant:
        def locations(self, _conn):
            return ()

        def preflight(self):
            pass

        def prepare(self, _conn):
            msg = "private-participant-error"
            raise RuntimeError(msg)

    with pytest.raises(RotationError) as exc:
        rotate(old_key=keys[0], new_key=keys[1], participants=[Participant()], **rotation_options(database))
    assert "private-participant-error" not in str(exc.value)
    with database[0].connect() as conn:
        assert audit(conn, keys[0]).failures == []
        assert conn.execute(text("SELECT count(*) FROM secret_rotation")).scalar_one() == 0


def test_cli_reads_named_env_keys_and_emits_bound_receipt(database, keys, monkeypatch, tmp_path):
    from langflow.cli.secrets import secrets_app
    from typer.testing import CliRunner

    monkeypatch.setenv("TEST_ROTATION_OLD", keys[0])
    monkeypatch.setenv("TEST_ROTATION_NEW", keys[1])
    monkeypatch.setenv("TEST_ROTATION_DATABASE", str(database[0].url))
    monkeypatch.setattr("langflow.cli.secrets.load_participants", lambda: ())
    receipt_file = tmp_path / "receipt.json"
    result = CliRunner().invoke(
        secrets_app,
        [
            "rotate",
            "--old-key-env",
            "TEST_ROTATION_OLD",
            "--new-key-env",
            "TEST_ROTATION_NEW",
            "--database-url-env",
            "TEST_ROTATION_DATABASE",
            "--writers-stopped",
            "--backup-file",
            str(database[1]),
            "--backup-sha256",
            rotation_options(database)["backup_sha256"],
            "--instance-uid",
            "instance-123",
            "--receipt-file",
            str(receipt_file),
        ],
    )
    assert result.exit_code == 0, result.output
    assert keys[0] not in result.output
    assert keys[1] not in result.output
    receipt = json.loads(receipt_file.read_text())
    assert receipt["instance_uid"] == "instance-123"
    assert receipt["previous_key_fingerprint"] == receipt_fingerprint(keys[0])
    assert receipt["key_fingerprint"] == receipt_fingerprint(keys[1])
    assert receipt["status"] == "completed"
    assert json.loads(result.output)["receipt"] == receipt
    with database[0].connect() as conn:
        assert conn.execute(text("SELECT instance_uid FROM secret_rotation")).scalar_one() == "instance-123"
        assert (
            conn.execute(text("SELECT old_fingerprint FROM secret_rotation")).scalar_one()
            == receipt["previous_key_fingerprint"]
        )
        assert (
            conn.execute(text("SELECT new_fingerprint FROM secret_rotation")).scalar_one() == receipt["key_fingerprint"]
        )


def test_enterprise_storage_cannot_be_skipped_without_participant(database, keys):
    with database[0].begin() as conn:
        conn.execute(text("CREATE TABLE sso_connection_revision (id TEXT PRIMARY KEY, revision_data JSON)"))
        with pytest.raises(RotationError, match="matching rotation participant"):
            audit(conn, keys[0])


def test_encrypt_with_key_defaults_to_v2_and_can_write_fernet(keys):
    key = keys[0]
    default = encrypt_with_key("private-value", key)
    fernet = encrypt_with_key("private-value", key, FERNET)

    assert formats.value_format(default) == AES_256_GCM
    assert formats.v2_key_id(default) == secret_key_id(key)
    assert formats.value_format(encrypt_with_key("private-value", key, AES_256_GCM)) == AES_256_GCM
    assert formats.value_format(fernet) == FERNET
    assert Fernet(key.encode()).decrypt(fernet.encode()) == b"private-value"
    assert decrypt_with_key(default, key) == "private-value"
    assert decrypt_with_key(fernet, key) == "private-value"


@pytest.mark.parametrize("encryption_format", [SSO_AES_256_GCM, "aes-128-cbc", ""])
def test_encrypt_with_key_rejects_an_unknown_format(keys, encryption_format):
    with pytest.raises(ValueError, match="aes-256-gcm or fernet") as exc:
        encrypt_with_key("private-value", keys[0], encryption_format)
    assert keys[0] not in str(exc.value)


def test_decrypt_with_keys_returns_the_named_keys_index(keys, monkeypatch):
    active, fallback = keys
    stranger = Fernet.generate_key().decode()
    v2 = encrypt_with_key("private-v2", fallback, AES_256_GCM)
    fernet = encrypt_with_key("private-fernet", fallback, FERNET)
    foreign = encrypt_with_key("private-foreign", stranger, AES_256_GCM)
    derived_for = []
    derive_key = formats.derive_key

    def record(root, purpose):
        derived_for.append(root)
        return derive_key(root, purpose)

    monkeypatch.setattr(formats, "derive_key", record)

    assert decrypt_with_keys(v2, (active, fallback)) == ("private-v2", 1)
    # An lf:v2: value is opened only with the key it names.
    assert derived_for == [fallback]
    assert decrypt_with_keys(fernet, (active, fallback)) == ("private-fernet", 1)
    # The scan counts the ID a value names when no key has it.
    with pytest.raises(UnknownKeyIdError) as exc:
        decrypt_with_keys(foreign, (active, fallback))
    assert exc.value.key_id == secret_key_id(stranger)


@pytest.mark.parametrize("encryption_format", [FERNET, AES_256_GCM])
def test_migrate_value_keeps_each_format(keys, encryption_format):
    old, new = keys

    migrated = migrate_value(encrypt_with_key("private-value", old, encryption_format), old, new)

    assert migrated is not None
    assert formats.value_format(migrated) == encryption_format
    assert decrypt_with_key(migrated, new) == "private-value"
    with pytest.raises(InvalidToken):
        decrypt_with_key(migrated, old)


def test_migrate_mcp_config_moves_v2_values_and_leaves_plaintext(keys):
    old, new = keys
    stranger = Fernet.generate_key().decode()
    config = {
        "command": "uvx",
        "args": ["mcp-proxy", "--headers", "x-api-key", encrypt_with_key("private-header", old, AES_256_GCM)],
        "env": {
            "TOKEN": encrypt_with_key("private-token", old, AES_256_GCM),
            "LEGACY": encrypt_with_key("private-legacy", old, FERNET),
            "OTHER": encrypt_with_key("private-other", stranger, AES_256_GCM),
            "PLAIN": "not-a-secret",
        },
    }

    migrated, failed = migrate_mcp_config(config, old, new)

    # A v2 value no key opens is a failure, never plaintext to leave alone.
    assert failed == ["env.OTHER"]
    assert migrated["env"]["OTHER"] == config["env"]["OTHER"]
    assert decrypt_with_key(migrated["args"][3], new) == "private-header"
    assert decrypt_with_key(migrated["env"]["TOKEN"], new) == "private-token"
    assert formats.value_format(migrated["env"]["TOKEN"]) == AES_256_GCM
    assert decrypt_with_key(migrated["env"]["LEGACY"], new) == "private-legacy"
    assert formats.value_format(migrated["env"]["LEGACY"]) == FERNET
    assert migrated["env"]["PLAIN"] == "not-a-secret"
    assert migrated["command"] == "uvx"


def store_variable(engine, row_id, value):
    with engine.begin() as conn:
        conn.execute(text("UPDATE variable SET value = :value WHERE id = :id"), {"id": row_id, "value": value})


def stored_variable(engine, row_id):
    with engine.connect() as conn:
        return conn.execute(text("SELECT value FROM variable WHERE id = :id"), {"id": row_id}).scalar_one()


def mixed_formats(engine, key):
    """Store variable 0 as a Fernet token and variable 1 as an lf:v2: value, both under ``key``."""
    store_variable(engine, "0", encrypt_with_key("private-0", key, FERNET))
    store_variable(engine, "1", encrypt_with_key("private-1", key, AES_256_GCM))


def test_audit_reports_by_format(database, keys):
    engine, _ = database
    key = keys[0]
    with engine.begin() as conn:
        # Keep three credentials and the SSO secret.
        conn.execute(text("DELETE FROM variable WHERE id NOT IN ('0', '1', '2')"))
        for table in ("trigger_cleanup", "connection_oauth", "job", "mcp_server"):
            conn.execute(text(f"DELETE FROM {table}"))  # noqa: S608
    mixed_formats(engine, key)
    store_variable(engine, "2", encrypt_with_key("private-2", key, AES_256_GCM))

    with engine.connect() as conn:
        report = audit(conn, key)

    assert report.by_format == {"aes-256-gcm": 2, "fernet": 1, "sso-aes-256-gcm": 1}
    assert report.encrypted == 4
    assert report.missing_key_ids == {}


def test_audit_reports_a_missing_key_id_and_counts_the_row_unreadable(database, keys):
    engine, _ = database
    active, fallback = keys
    stranger = Fernet.generate_key().decode()
    store_variable(engine, "3", encrypt_with_key("private-3", stranger, AES_256_GCM))
    # A Fernet token names no key, so it is unreadable without adding a missing ID.
    store_variable(engine, "4", encrypt_with_key("private-4", stranger, FERNET))

    with engine.connect() as conn:
        report = audit(conn, active, fallbacks=(fallback,))

    assert report.missing_key_ids == {secret_key_id(stranger): 1}
    assert [(item.table, item.row_id, item.reason) for item in report.failures] == [
        ("variable", "3", "unreadable_secret"),
        ("variable", "4", "unreadable_secret"),
    ]
    assert report.encrypted == 11
    assert stranger not in repr(report)
    assert "private-" not in repr(report)


@pytest.mark.parametrize(
    "malformed",
    [
        "lf:v2:aaaaaaaa",
        f"lf:v2:{'a' * 15}:{PAYLOAD}",
        f"lf:v2:{'A' * 16}:{PAYLOAD}",
        f"lf:v2:{'a' * 16}:not+base64/",
    ],
    ids=["cut-off", "short-key-id", "uppercase-key-id", "bad-base64"],
)
def test_audit_treats_a_malformed_v2_value_as_unreadable_not_plaintext(database, keys, malformed):
    engine, _ = database
    # mcp_server.config is a location that allows legacy plaintext.
    config = json.dumps({"env": {"TOKEN": malformed}})
    with engine.begin() as conn:
        conn.execute(text("UPDATE mcp_server SET config = :value"), {"value": config})

    with engine.connect() as conn:
        report = audit(conn, keys[0])

    assert [(item.table, item.row_id, item.reason) for item in report.failures] == [
        ("mcp_server", "mcp", "unreadable_secret")
    ]
    assert report.plaintext == []
    assert report.missing_key_ids == {}


def test_off_format_ignores_sso(database, keys):
    engine, _ = database
    mixed_formats(engine, keys[0])
    with engine.connect() as conn:
        report = audit(conn, keys[0])

    assert report.by_format[SSO_AES_256_GCM] == 1
    assert off_format(report, AES_256_GCM) == report.by_format[FERNET]
    assert off_format(report, FERNET) == report.by_format[AES_256_GCM]
    # Every readable value but the SSO secret is in one switchable format or the other.
    assert off_format(report, AES_256_GCM) + off_format(report, FERNET) == report.encrypted - 1
    only_sso = AuditReport(encrypted=2, by_format={SSO_AES_256_GCM: 2})
    assert off_format(only_sso, AES_256_GCM) == off_format(only_sso, FERNET) == 0
    with pytest.raises(ValueError, match="aes-256-gcm or fernet"):
        off_format(report, SSO_AES_256_GCM)


def test_rotate_keeps_each_values_format_by_default(database, keys):
    old, new = keys
    engine, _ = database
    mixed_formats(engine, old)
    with engine.connect() as conn:
        before = audit(conn, old)

    rotate(old_key=old, new_key=new, **rotation_options(database))

    with engine.connect() as conn:
        after = audit(conn, new)
    assert after.failures == []
    assert after.by_format == before.by_format
    fernet, v2 = stored_variable(engine, "0"), stored_variable(engine, "1")
    assert formats.value_format(fernet) == FERNET
    assert decrypt_with_key(fernet, new) == "private-0"
    assert formats.v2_key_id(v2) == secret_key_id(new)
    assert decrypt_with_key(v2, new) == "private-1"


@pytest.mark.parametrize("target", [AES_256_GCM, FERNET])
def test_rotate_with_encryption_format_converts(database, keys, target):
    old, new = keys
    engine, _ = database
    mixed_formats(engine, old)

    report = rotate(old_key=old, new_key=new, encryption_format=target, **rotation_options(database))

    with engine.connect() as conn:
        after = audit(conn, new)
    assert after.failures == []
    assert after.by_format == {target: report.encrypted - 1, SSO_AES_256_GCM: 1}
    assert off_format(after, target) == 0
    for row_id in ("0", "1"):
        value = stored_variable(engine, row_id)
        assert formats.value_format(value) == target
        assert decrypt_with_key(value, new) == f"private-{row_id}"


@pytest.mark.parametrize("target", [AES_256_GCM, FERNET, None])
def test_rotate_never_rewrites_an_sso_value_into_another_format(database, keys, target):
    old, new = keys

    rotate(old_key=old, new_key=new, encryption_format=target, **rotation_options(database))

    with database[0].connect() as conn:
        sso = conn.execute(text("SELECT client_secret_encrypted FROM sso_config")).scalar_one()
        report = audit(conn, new)
    assert sso.startswith(f"{SSO_ENVELOPE_HEADER}:")
    assert decrypt_sso_secret_with_key(sso, new) == "private-sso"
    assert report.by_format[SSO_AES_256_GCM] == 1


@pytest.mark.parametrize("target", [SSO_AES_256_GCM, "aes-128-cbc"])
def test_rotate_refuses_an_unknown_encryption_format(database, keys, target):
    with pytest.raises(RotationError, match="aes-256-gcm or fernet"):
        rotate(old_key=keys[0], new_key=keys[1], encryption_format=target, **rotation_options(database))
    with database[0].connect() as conn:
        assert audit(conn, keys[0]).failures == []
        assert conn.execute(text("SELECT count(*) FROM secret_rotation")).scalar_one() == 0


def test_audit_tells_an_unencrypted_credential_from_one_no_key_opens(database, keys):
    """Checking the keys can't fix a value that was never encrypted, so its reason has to say so."""
    engine = database[0]
    store_variable(engine, "3", encrypt_with_key("private-3", Fernet.generate_key().decode(), AES_256_GCM))
    store_variable(engine, "4", "typed-in-plaintext")

    with engine.connect() as conn:
        report = audit(conn, keys[0])

    assert [(item.table, item.row_id, item.reason) for item in report.failures] == [
        ("variable", "3", "unreadable_secret"),
        ("variable", "4", "not_encrypted"),
    ]
    assert "typed-in-plaintext" not in repr(report)
