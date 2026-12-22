"""Online re-encryption moves values to the active key and the target format, never overwriting a concurrent write."""

import base64
import json
import os
import warnings
from contextlib import contextmanager
from dataclasses import asdict
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from langflow.services.auth.keyring import secret_key_id
from langflow.services.database.models.user.model import User
from langflow.services.secrets import online, rotation
from langflow.services.secrets.crypto import (
    SSO_ENVELOPE_HEADER,
    decrypt_sso_secret_with_key,
    decrypt_with_key,
    encrypt_sso_secret_with_key,
    encrypt_with_key,
)
from langflow.services.secrets.formats import AES_256_GCM, FERNET, SSO_AES_256_GCM, v2_key_id, value_format
from langflow.services.secrets.online import reencrypt
from langflow.services.secrets.rotation import RotationError, SecretLocation, audit, off_format
from sqlalchemy import JSON, MetaData, Table, Text, cast, create_engine, event, inspect, select, text
from sqlalchemy.exc import SAWarning
from sqlmodel import Session

OVERRIDES = '{"version":1,"overrides":{"globals":{"secret":"x"}}}'
# Unpadded base64url long enough to hold a nonce and a tag.
PAYLOAD = base64.urlsafe_b64encode(bytes(40)).rstrip(b"=").decode()


@pytest.fixture
def keys():
    """The old key (now a fallback), the new active key, and a stranger key that is neither."""
    return Fernet.generate_key().decode(), Fernet.generate_key().decode(), Fernet.generate_key().decode()


@pytest.fixture
def engine(tmp_path, keys, seeded_engine):
    """The seeded database, every value written under the old key."""
    return seeded_engine(tmp_path, keys[0])


@pytest.fixture
def active_engine(tmp_path, keys, seeded_engine):
    """The seeded database, every value written as lf:v2: under the active key and none under a fallback."""
    return seeded_engine(tmp_path, keys[1])


@contextmanager
def recorded_updates(engine):
    """Collect the text of every UPDATE statement the engine runs inside the block."""
    statements = []

    def record(_conn, _cursor, statement, *_args):
        if statement.lstrip().upper().startswith("UPDATE"):
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", record)


def snapshot(engine):
    """Every row of every table, each column read as stored text."""
    with engine.connect() as conn:
        rows = {}
        for name in sorted(inspect(conn).get_table_names()):
            table = Table(name, MetaData(), autoload_with=conn)
            statement = select(*(cast(column, Text) for column in table.c)).order_by(*table.primary_key)
            rows[name] = conn.execute(statement).fetchall()
        return rows


def scalar(engine, statement, **params):
    with engine.connect() as conn:
        return conn.execute(text(statement), params).scalar_one()


def write(engine, statement, **params):
    with engine.begin() as conn:
        conn.execute(text(statement), params)


class Participant:
    """A participant that records every hook the command calls."""

    def __init__(self, locations=()):
        self._locations = tuple(locations)
        self.calls = []

    def locations(self, _conn):
        self.calls.append("locations")
        return self._locations

    def preflight(self):
        self.calls.append("preflight")

    def prepare(self, _conn):
        self.calls.append("prepare")


class OnlineParticipant(Participant):
    supports_online_reencrypt = True


class OfflineParticipant(Participant):
    supports_online_reencrypt = False


@pytest.mark.parametrize("batch_size", [1, 3, 200])
def test_reencrypt_moves_every_fallback_value_to_active_key(engine, keys, batch_size):
    old, new, _ = keys
    write(engine, "INSERT INTO variable VALUES ('generic', 'Generic', 'plain-generic')")
    with engine.connect() as conn:
        before = audit(conn, old)
    assert before.encrypted == 13

    report = reencrypt(
        engine=engine, active_key=new, fallback_keys=(old,), encryption_format=AES_256_GCM, batch_size=batch_size
    )

    assert (report.passes, report.reencrypted, report.misses) == (2, 13, 0)
    assert report.audit.failures == []
    assert report.audit.by_key == {secret_key_id(new): 13}
    assert report.audit.under_fallback == 0
    with engine.connect() as conn:
        after = audit(conn, new)
    assert after.failures == []
    assert after.encrypted == before.encrypted
    assert after.plaintext == before.plaintext
    with engine.connect() as conn:
        credentials = conn.execute(text("SELECT value FROM variable WHERE type = 'Credential' ORDER BY id")).scalars()
        assert [decrypt_with_key(value, new) for value in credentials] == [f"private-{index}" for index in range(8)]
    assert scalar(engine, "SELECT value FROM variable WHERE id = 'generic'") == "plain-generic"
    job = json.loads(scalar(engine, "SELECT job_metadata FROM job"))
    assert job["preserve"] == 1
    assert decrypt_with_key(job["request_overrides"], new) == OVERRIDES
    config = json.loads(scalar(engine, "SELECT config FROM mcp_server"))
    assert config["headers"] == {"Authorization": "legacy-plaintext"}
    assert decrypt_with_key(config["env"]["TOKEN"], new) == "private-mcp"
    assert decrypt_sso_secret_with_key(scalar(engine, "SELECT client_secret_encrypted FROM sso_config"), new) == (
        "private-sso"
    )
    assert "private-" not in repr(report)


def test_converts_a_fernet_value_under_the_active_key(active_engine, keys):
    """With no fallback key, a Fernet value under the active key becomes lf:v2:, and no other row is written."""
    _, new, _ = keys
    write(
        active_engine,
        "UPDATE variable SET value = :value WHERE id = '0'",
        value=encrypt_with_key("private-0", new, FERNET),
    )
    metadata = {
        "request_overrides_format": "fernet-json-v1",
        "request_overrides": encrypt_with_key(OVERRIDES, new, FERNET),
        "preserve": 1,
    }
    write(active_engine, "UPDATE job SET job_metadata = :value", value=json.dumps(metadata))
    before = snapshot(active_engine)

    report = reencrypt(engine=active_engine, active_key=new, fallback_keys=(), encryption_format=AES_256_GCM)

    assert (report.passes, report.reencrypted, report.misses) == (2, 2, 0)
    assert report.audit.failures == []
    assert report.audit.under_fallback == 0
    assert report.audit.by_format == {AES_256_GCM: 12, SSO_AES_256_GCM: 1}
    stored = scalar(active_engine, "SELECT value FROM variable WHERE id = '0'")
    assert value_format(stored) == AES_256_GCM
    assert decrypt_with_key(stored, new) == "private-0"
    job = json.loads(scalar(active_engine, "SELECT job_metadata FROM job"))
    assert value_format(job["request_overrides"]) == AES_256_GCM
    assert decrypt_with_key(job["request_overrides"], new) == OVERRIDES
    assert job["preserve"] == 1
    after = snapshot(active_engine)
    assert {name for name in after if after[name] != before[name]} == {"variable", "job"}
    assert after["variable"][1:] == before["variable"][1:]


def test_converts_back_to_fernet(active_engine, keys):
    """Before a downgrade, every lf:v2: value becomes a Fernet token a released version reads; SSO keeps its own."""
    _, new, _ = keys
    sso = scalar(active_engine, "SELECT client_secret_encrypted FROM sso_config")

    report = reencrypt(engine=active_engine, active_key=new, fallback_keys=(), encryption_format=FERNET)

    assert (report.passes, report.reencrypted, report.misses) == (2, 12, 0)
    assert report.audit.failures == []
    assert report.audit.by_format == {FERNET: 12, SSO_AES_256_GCM: 1}
    assert off_format(report.audit, FERNET) == 0
    with active_engine.connect() as conn:
        credentials = conn.execute(text("SELECT value FROM variable ORDER BY id")).scalars().all()
    assert [value_format(value) for value in credentials] == [FERNET] * 8
    assert [Fernet(new.encode()).decrypt(value.encode()).decode() for value in credentials] == [
        f"private-{index}" for index in range(8)
    ]
    config = json.loads(scalar(active_engine, "SELECT config FROM mcp_server"))
    assert value_format(config["env"]["TOKEN"]) == FERNET
    assert decrypt_with_key(config["env"]["TOKEN"], new) == "private-mcp"
    assert config["headers"] == {"Authorization": "legacy-plaintext"}
    assert scalar(active_engine, "SELECT client_secret_encrypted FROM sso_config") == sso


def test_moves_key_and_format_in_one_write(engine, keys):
    """A Fernet value under a fallback key reaches the active key and the target format in one write of its row."""
    old, new, _ = keys
    write(engine, "UPDATE variable SET value = :value WHERE id = '0'", value=encrypt_with_key("private-0", old, FERNET))

    with recorded_updates(engine) as updates:
        report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,), encryption_format=AES_256_GCM)

    # The first pass writes each of the 13 rows once; the second finds nothing left to change.
    assert (report.passes, report.reencrypted, report.misses) == (2, 13, 0)
    assert len(updates) == 13
    stored = scalar(engine, "SELECT value FROM variable WHERE id = '0'")
    assert value_format(stored) == AES_256_GCM
    assert v2_key_id(stored) == secret_key_id(new)
    assert decrypt_with_key(stored, new) == "private-0"
    assert report.audit.under_fallback == 0
    assert off_format(report.audit, AES_256_GCM) == 0


def test_moves_a_fernet_value_off_a_fallback_and_keeps_it_fernet(tmp_path, keys, seeded_engine):
    """A deployment held in legacy mode rotates with target fernet: each value moves key and stays a Fernet token."""
    old, new, _ = keys
    engine = seeded_engine(tmp_path, old, FERNET)

    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,), encryption_format=FERNET)

    assert (report.passes, report.reencrypted, report.misses) == (2, 13, 0)
    assert report.audit.failures == []
    assert report.audit.under_fallback == 0
    assert report.audit.by_key == {secret_key_id(new): 13}
    assert report.audit.by_format == {FERNET: 12, SSO_AES_256_GCM: 1}
    with engine.connect() as conn:
        credentials = conn.execute(text("SELECT value FROM variable ORDER BY id")).scalars().all()
    assert [value_format(value) for value in credentials] == [FERNET] * 8
    # Under the active key itself, so a released version or a legacy process with that key reads them.
    assert [Fernet(new.encode()).decrypt(value.encode()).decode() for value in credentials] == [
        f"private-{index}" for index in range(8)
    ]
    config = json.loads(scalar(engine, "SELECT config FROM mcp_server"))
    assert value_format(config["env"]["TOKEN"]) == FERNET
    assert decrypt_with_key(config["env"]["TOKEN"], new) == "private-mcp"


def test_json_row_with_mixed_formats_and_keys_is_one_write(engine, keys):
    """Every value in a JSON row that needs a new key, a new format, or both changes in one write of the row."""
    old, new, _ = keys
    right = encrypt_with_key("private-right", new, AES_256_GCM)
    env = {
        "OLD_FERNET": encrypt_with_key("private-old-fernet", old, FERNET),
        "OLD_V2": encrypt_with_key("private-old-v2", old, AES_256_GCM),
        "NEW_FERNET": encrypt_with_key("private-new-fernet", new, FERNET),
        "RIGHT": right,
    }
    config = {"env": env, "headers": {"Authorization": "legacy-plaintext"}}
    write(engine, "UPDATE mcp_server SET config = :value", value=json.dumps(config))

    with recorded_updates(engine) as updates:
        report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,), encryption_format=AES_256_GCM)

    assert sum("mcp_server" in statement for statement in updates) == 1
    # The 12 other seeded values were under the old key; three of this row's four values change.
    assert (report.passes, report.reencrypted, report.misses) == (2, 15, 0)
    stored = json.loads(scalar(engine, "SELECT config FROM mcp_server"))
    assert list(stored["env"]) == list(env)
    assert stored["env"]["RIGHT"] == right
    for name, value in stored["env"].items():
        assert value_format(value) == AES_256_GCM
        assert decrypt_with_key(value, new) == f"private-{name.lower().replace('_', '-')}"
    assert stored["headers"] == {"Authorization": "legacy-plaintext"}


@pytest.mark.parametrize("target", [AES_256_GCM, FERNET])
def test_leaves_a_value_already_right(active_engine, keys, target):
    """A value under the active key in the target format is never rewritten, even with a fallback key configured."""
    old, new, _ = keys
    if target == FERNET:
        reencrypt(engine=active_engine, active_key=new, fallback_keys=(), encryption_format=FERNET)
    before = snapshot(active_engine)

    with recorded_updates(active_engine) as updates:
        report = reencrypt(engine=active_engine, active_key=new, fallback_keys=(old,), encryption_format=target)

    assert (report.passes, report.reencrypted, report.misses) == (1, 0, 0)
    assert updates == []
    assert snapshot(active_engine) == before
    assert off_format(report.audit, target) == 0


@pytest.mark.parametrize("target", [AES_256_GCM, FERNET])
def test_never_converts_an_sso_value(engine, keys, target):
    """An SSO client secret keeps its envelope: left alone under the active key, moved as an envelope off a fallback."""
    old, new, _ = keys
    active_sso = encrypt_sso_secret_with_key("private-sso-active", new)
    write(engine, "INSERT INTO sso_config VALUES ('sso-active', :value)", value=active_sso)

    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,), encryption_format=target)

    assert scalar(engine, "SELECT client_secret_encrypted FROM sso_config WHERE id = 'sso-active'") == active_sso
    moved = scalar(engine, "SELECT client_secret_encrypted FROM sso_config WHERE id = 'sso'")
    assert moved.startswith(f"{SSO_ENVELOPE_HEADER}:")
    assert decrypt_sso_secret_with_key(moved, new) == "private-sso"
    assert report.audit.by_format[SSO_AES_256_GCM] == 2
    assert report.audit.under_fallback == 0
    assert off_format(report.audit, target) == 0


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
def test_leaves_a_malformed_v2_value_untouched_and_reports_the_row(engine, keys, malformed):
    """A value with the lf:v2: prefix that is not well formed is unreadable, never plaintext, and never rewritten."""
    old, new, _ = keys
    # mcp_server.config allows legacy plaintext; a credential variable does not.
    config = json.dumps({"env": {"TOKEN": malformed}})
    write(engine, "UPDATE mcp_server SET config = :value", value=config)
    write(engine, "UPDATE variable SET value = :value WHERE id = '5'", value=malformed)

    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,), encryption_format=AES_256_GCM)

    assert scalar(engine, "SELECT config FROM mcp_server") == config
    assert scalar(engine, "SELECT value FROM variable WHERE id = '5'") == malformed
    assert [(item.table, item.row_id, item.reason) for item in report.audit.failures] == [
        ("variable", "5", "unreadable_secret"),
        ("mcp_server", "mcp", "unreadable_secret"),
    ]
    assert report.audit.plaintext == []
    assert report.audit.missing_key_ids == {}
    assert (report.reencrypted, report.misses) == (11, 0)
    assert report.audit.under_fallback == 0


@pytest.mark.parametrize("target", [AES_256_GCM, FERNET])
def test_report_names_the_target_format(engine, keys, target):
    old, new, _ = keys

    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,), encryption_format=target)

    assert report.encryption_format == target
    assert asdict(report)["encryption_format"] == target
    assert off_format(report.audit, target) == 0
    assert "private-" not in repr(report)


@pytest.mark.parametrize("target", [SSO_AES_256_GCM, "aes-128-cbc", ""])
def test_reencrypt_refuses_an_unknown_encryption_format(engine, keys, target):
    old, new, _ = keys
    before = snapshot(engine)

    with pytest.raises(RotationError, match="aes-256-gcm or fernet"):
        reencrypt(engine=engine, active_key=new, fallback_keys=(old,), encryption_format=target)

    assert snapshot(engine) == before


def test_compare_and_swap_miss_during_a_format_conversion(active_engine, keys, monkeypatch):
    """An app write that lands between the read and the write of a conversion is kept and counted as a miss."""
    _, new, _ = keys
    write(
        active_engine,
        "UPDATE variable SET value = :value WHERE id = '0'",
        value=encrypt_with_key("private-0", new, FERNET),
    )
    concurrent = encrypt_with_key("private-concurrent", new, AES_256_GCM)
    raced = []
    original = rotation.encrypt_with_key

    def encrypt_while_the_app_writes(plaintext, key, encryption_format):
        if not raced:
            raced.append(plaintext)
            # An app process saves this row after the pass read it and before the pass writes it.
            write(active_engine, "UPDATE variable SET value = :value WHERE id = '0'", value=concurrent)
        return original(plaintext, key, encryption_format)

    monkeypatch.setattr(rotation, "encrypt_with_key", encrypt_while_the_app_writes)

    report = reencrypt(engine=active_engine, active_key=new, fallback_keys=(), encryption_format=AES_256_GCM)

    assert raced == ["private-0"]
    # The next pass finds the app's value already in the target format, so nothing is converted.
    assert (report.passes, report.reencrypted, report.misses) == (2, 0, 1)
    assert off_format(report.audit, AES_256_GCM) == 0
    assert scalar(active_engine, "SELECT value FROM variable WHERE id = '0'") == concurrent


def test_reencrypt_skips_a_variable_that_changed_type(active_engine, keys, monkeypatch):
    _, new, _ = keys
    stored = encrypt_with_key("private-0", new, FERNET)
    write(active_engine, "UPDATE variable SET value = :value WHERE id = '0'", value=stored)
    original = rotation.encrypt_with_key

    def change_type_before_update(*args):
        write(active_engine, "UPDATE variable SET type = 'Generic' WHERE id = '0'")
        return original(*args)

    monkeypatch.setattr(rotation, "encrypt_with_key", change_type_before_update)
    report = reencrypt(engine=active_engine, active_key=new, fallback_keys=(), encryption_format=AES_256_GCM)

    assert (report.reencrypted, report.misses) == (0, 1)
    assert scalar(active_engine, "SELECT value FROM variable WHERE id = '0'") == stored


def test_reencrypt_twice_changes_nothing(engine, keys):
    old, new, _ = keys
    reencrypt(engine=engine, active_key=new, fallback_keys=(old,), encryption_format=AES_256_GCM)
    first = snapshot(engine)

    second = reencrypt(engine=engine, active_key=new, fallback_keys=(old,), encryption_format=AES_256_GCM)

    assert (second.passes, second.reencrypted, second.misses) == (1, 0, 0)
    assert second.audit.under_fallback == 0
    assert snapshot(engine) == first


@pytest.mark.parametrize(
    ("stray_format", "allow_missing_key_ids"),
    [(FERNET, False), (FERNET, True), (AES_256_GCM, True)],
    ids=["fernet", "fernet-with-the-flag", "v2-with-the-flag"],
)
def test_reencrypt_reports_and_keeps_unreadable_values(engine, keys, stray_format, allow_missing_key_ids):
    """An unreadable value is left alone and reported. One that names a missing key ID needs the flag to go on."""
    old, new, stranger = keys
    stray = encrypt_with_key("private-stray", stranger, stray_format)
    write(engine, "UPDATE variable SET value = :value WHERE id = '5'", value=stray)

    report = reencrypt(
        engine=engine,
        active_key=new,
        fallback_keys=(old,),
        encryption_format=AES_256_GCM,
        allow_missing_key_ids=allow_missing_key_ids,
    )

    assert (report.passes, report.reencrypted, report.misses) == (2, 12, 0)
    assert [(item.table, item.row_id, item.reason) for item in report.audit.failures] == [
        ("variable", "5", "unreadable_secret")
    ]
    assert report.audit.under_fallback == 0
    assert report.audit.missing_key_ids == ({secret_key_id(stranger): 1} if stray_format == AES_256_GCM else {})
    assert scalar(engine, "SELECT value FROM variable WHERE id = '5'") == stray
    assert "private-" not in repr(report)


def _assert_refused_over(exc_info, missing_key_id: str, count: int, *keys: str) -> None:
    message = str(exc_info.value)
    assert missing_key_id in message
    assert "--allow-missing-key-ids" in message
    assert exc_info.value.report.missing_key_ids == {missing_key_id: count}
    for key in keys:
        assert key.strip() not in message
    assert "private-" not in message


def test_reencrypt_refuses_values_that_name_a_key_id_the_shell_lacks(tmp_path, keys, seeded_engine):
    """Values written under a key with a trailing newline name an ID the same key without it lacks, so nothing moves."""
    old, new, _ = keys
    engine = seeded_engine(tmp_path, old + "\n")
    before = snapshot(engine)

    with recorded_updates(engine) as updates, pytest.raises(RotationError) as exc_info:
        reencrypt(engine=engine, active_key=new, fallback_keys=(old,), encryption_format=AES_256_GCM)

    assert updates == []
    assert snapshot(engine) == before
    # Twelve lf:v2: values; the SSO client secret has its own envelope and names no key ID.
    _assert_refused_over(exc_info, secret_key_id(old + "\n"), 12, *keys)


def test_reencrypt_refuses_a_shell_key_that_differs_by_a_newline(tmp_path, keys, seeded_engine):
    """Fernet opens the processes' values with the shell's key, but one lf:v2: value shows the strings differ."""
    old, _, _ = keys
    written_with = old + "\n"  # as a process that reads its key from a file holds it
    engine = seeded_engine(tmp_path, written_with, FERNET)
    write(
        engine,
        "UPDATE variable SET value = :value WHERE id = '0'",
        value=encrypt_with_key("private-0", written_with, AES_256_GCM),
    )
    with engine.connect() as conn:
        # Without the check, the shell would open every Fernet value and rewrite it under its own key ID.
        assert audit(conn, old).by_format == {FERNET: 11}
    before = snapshot(engine)

    with recorded_updates(engine) as updates, pytest.raises(RotationError) as exc_info:
        reencrypt(engine=engine, active_key=old, fallback_keys=(), encryption_format=AES_256_GCM)

    assert updates == []
    assert snapshot(engine) == before
    _assert_refused_over(exc_info, secret_key_id(written_with), 1, *keys)


@pytest.mark.parametrize("unreadable_first", [False, True], ids=["fallback-value-first", "unreadable-value-first"])
def test_reencrypt_moves_each_value_beside_an_unreadable_one(engine, keys, unreadable_first):
    """Each value is handled on its own: an unreadable value never stops its row's fallback values from moving."""
    old, new, stranger = keys
    token, other = encrypt_with_key("private-mcp", old), encrypt_with_key("private-other", stranger, FERNET)
    env = {"OTHER": other, "TOKEN": token} if unreadable_first else {"TOKEN": token, "OTHER": other}
    write(engine, "UPDATE mcp_server SET config = :value", value=json.dumps({"env": env}))

    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,), encryption_format=AES_256_GCM)

    stored = json.loads(scalar(engine, "SELECT config FROM mcp_server"))
    assert list(stored["env"]) == list(env)
    assert decrypt_with_key(stored["env"]["TOKEN"], new) == "private-mcp"
    assert stored["env"]["OTHER"] == other
    assert (report.reencrypted, report.misses) == (13, 0)
    assert [(item.table, item.row_id, item.reason) for item in report.audit.failures] == [
        ("mcp_server", "mcp", "unreadable_secret")
    ]
    assert report.audit.under_fallback == 0


def test_reencrypt_miss_does_not_overwrite_concurrent_write(engine, keys, monkeypatch):
    old, new, _ = keys
    concurrent = encrypt_with_key("private-concurrent", new)
    raced = []
    original = rotation.encrypt_with_key

    def encrypt_while_the_app_writes(plaintext, key, encryption_format):
        if not raced:
            raced.append(plaintext)
            # An app process saves this row after the pass read it and before the pass writes it.
            write(engine, "UPDATE variable SET value = :value WHERE id = '0'", value=concurrent)
        return original(plaintext, key, encryption_format)

    monkeypatch.setattr(rotation, "encrypt_with_key", encrypt_while_the_app_writes)

    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,), encryption_format=AES_256_GCM)

    assert raced == ["private-0"]
    assert report.misses >= 1
    assert report.reencrypted == 12
    assert report.audit.under_fallback == 0
    assert scalar(engine, "SELECT value FROM variable WHERE id = '0'") == concurrent


def test_reencrypt_fixes_stale_write_back_on_next_pass(engine, keys, monkeypatch):
    old, new, _ = keys
    original = online._run_pass
    results = []

    def pass_then_write_back(*args, **kwargs):
        result = original(*args, **kwargs)
        results.append(tuple(result))
        if len(results) == 1:
            # An app process that read the row before the pass writes the old-key value back.
            write(
                engine,
                "UPDATE variable SET value = :value WHERE id = '3'",
                value=encrypt_with_key("private-3", old),
            )
        return result

    monkeypatch.setattr(online, "_run_pass", pass_then_write_back)

    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,), encryption_format=AES_256_GCM)

    assert report.passes >= 2
    assert results[:2] == [(13, 0), (1, 0)]
    assert report.audit.under_fallback == 0
    assert decrypt_with_key(scalar(engine, "SELECT value FROM variable WHERE id = '3'"), new) == "private-3"


def test_reencrypt_stops_after_max_passes(engine, keys, monkeypatch):
    old, new, _ = keys
    original = online._run_pass

    def pass_then_write_back(*args, **kwargs):
        result = original(*args, **kwargs)
        write(engine, "UPDATE variable SET value = :value WHERE id = '3'", value=encrypt_with_key("private-3", old))
        return result

    monkeypatch.setattr(online, "_run_pass", pass_then_write_back)

    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,), encryption_format=AES_256_GCM, max_passes=3)

    assert report.passes == 3
    assert report.reencrypted == 15
    assert report.audit.under_fallback == 1


@pytest.mark.parametrize("refused", [Participant, OfflineParticipant])
def test_reencrypt_refuses_participant_without_online_support(engine, keys, refused):
    old, new, _ = keys
    before = snapshot(engine)
    accepted, participant = OnlineParticipant(), refused()

    with pytest.raises(RotationError, match="online re-encryption"):
        reencrypt(
            engine=engine,
            active_key=new,
            fallback_keys=(old,),
            encryption_format=AES_256_GCM,
            participants=[accepted, participant],
        )

    assert snapshot(engine) == before
    assert accepted.calls == []
    assert participant.calls == []


def test_reencrypt_includes_online_participant_locations_without_offline_hooks(engine, keys):
    old, new, _ = keys
    write(engine, "CREATE TABLE enterprise_secret (id TEXT PRIMARY KEY, secret TEXT)")
    write(engine, "INSERT INTO enterprise_secret VALUES ('e', :value)", value=encrypt_with_key("private-e", old))
    participant = OnlineParticipant([SecretLocation("enterprise_secret", "id", "secret")])

    report = reencrypt(
        engine=engine,
        active_key=new,
        fallback_keys=(old,),
        encryption_format=AES_256_GCM,
        participants=[participant],
    )

    assert report.reencrypted == 14
    assert report.audit.encrypted == 14
    assert report.audit.under_fallback == 0
    assert decrypt_with_key(scalar(engine, "SELECT secret FROM enterprise_secret"), new) == "private-e"
    assert set(participant.calls) == {"locations"}


def test_reencrypt_refuses_enterprise_tables_without_participant(engine, keys):
    old, new, _ = keys
    write(engine, "CREATE TABLE sso_connection_revision (id TEXT PRIMARY KEY, revision_data JSON)")
    before = snapshot(engine)

    with pytest.raises(RotationError, match="matching rotation participant"):
        reencrypt(engine=engine, active_key=new, fallback_keys=(old,), encryption_format=AES_256_GCM)

    assert snapshot(engine) == before


def test_reencrypt_skips_missing_tables(engine, keys):
    old, new, _ = keys
    write(engine, "DROP TABLE sso_config")

    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,), encryption_format=AES_256_GCM)

    assert (report.reencrypted, report.misses) == (12, 0)
    assert report.audit.encrypted == 12
    assert report.audit.failures == []
    assert report.audit.under_fallback == 0


def test_reencrypt_non_ascii_json_values_sqlite(engine, keys):
    old, new, _ = keys
    config = {
        "env": {"TOKEN": encrypt_with_key("tökén", old)},
        "headers": {"X-Greeting": "héllo"},
        "name": "sérveur",
    }
    metadata = {
        "request_overrides_format": "fernet-json-v1",
        "request_overrides": encrypt_with_key(OVERRIDES, old),
        "label": "héllo",
    }
    write(engine, "UPDATE mcp_server SET config = :value", value=json.dumps(config, ensure_ascii=False))
    write(engine, "UPDATE job SET job_metadata = :value", value=json.dumps(metadata, ensure_ascii=False))
    assert "héllo" in scalar(engine, "SELECT CAST(config AS TEXT) FROM mcp_server")
    with engine.connect() as conn:
        columns = {column["name"]: column["type"] for column in inspect(conn).get_columns("mcp_server")}
    assert isinstance(columns["config"], JSON)

    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,), encryption_format=AES_256_GCM)

    assert (report.reencrypted, report.misses) == (13, 0)
    assert report.audit.under_fallback == 0
    stored = json.loads(scalar(engine, "SELECT config FROM mcp_server"))
    assert stored["headers"] == {"X-Greeting": "héllo"}
    assert stored["name"] == "sérveur"
    assert decrypt_with_key(stored["env"]["TOKEN"], new) == "tökén"
    job = json.loads(scalar(engine, "SELECT job_metadata FROM job"))
    assert job["label"] == "héllo"
    assert decrypt_with_key(job["request_overrides"], new) == OVERRIDES


def test_reencrypt_sanitizes_unexpected_errors(engine, keys, monkeypatch):
    old, new, _ = keys

    def fail(*_args, **_kwargs):
        msg = f"driver detail {new} private-0"
        raise RuntimeError(msg)

    monkeypatch.setattr(online, "_run_pass", fail)

    with pytest.raises(RotationError) as exc:
        reencrypt(engine=engine, active_key=new, fallback_keys=(old,), encryption_format=AES_256_GCM)

    assert new not in str(exc.value)
    assert "private-0" not in str(exc.value)
    assert exc.value.__suppress_context__


def test_reencrypt_commits_each_row_on_its_own(engine, keys):
    """A write that fails partway keeps every row already written, and the error says a rerun is safe."""
    old, new, _ = keys
    updates = []

    def fail_second_update(_conn, _cursor, statement, *_args):
        if statement.lstrip().upper().startswith("UPDATE"):
            updates.append(statement)
            if len(updates) == 2:
                msg = f"driver detail {new} private-1"
                raise RuntimeError(msg)

    event.listen(engine, "before_cursor_execute", fail_second_update)
    try:
        with pytest.raises(RotationError) as exc:
            reencrypt(engine=engine, active_key=new, fallback_keys=(old,), encryption_format=AES_256_GCM)
    finally:
        event.remove(engine, "before_cursor_execute", fail_second_update)

    # Rows are written in primary key order: row 0 committed before row 1's write failed.
    assert decrypt_with_key(scalar(engine, "SELECT value FROM variable WHERE id = '0'"), new) == "private-0"
    assert decrypt_with_key(scalar(engine, "SELECT value FROM variable WHERE id = '1'"), old) == "private-1"
    assert str(exc.value) == (
        "Secret re-encryption failed. Check the database configuration and schema. Re-running it is safe."
    )
    assert exc.value.__suppress_context__

    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,), encryption_format=AES_256_GCM)

    assert report.reencrypted == 12
    assert report.audit.under_fallback == 0


@pytest.fixture
def app_user_table(tmp_path, keys):
    """The app's own ``user`` table, with its ``ix_user_username_lower`` expression index and one fallback value."""
    engine = create_engine(f"sqlite:///{tmp_path / 'app.db'}")
    User.__table__.create(engine)
    with Session(engine) as session:
        session.add(User(username="owner", password="hashed", store_api_key=encrypt_with_key("private-store", keys[0])))  # noqa: S106
        session.commit()
    # SQLite reflection skips expression indexes, so read the schema table to see that it exists.
    assert scalar(engine, "SELECT COUNT(*) FROM sqlite_master WHERE name = 'ix_user_username_lower'") == 1
    yield engine
    engine.dispose()


@pytest.mark.parametrize("command", ["audit", "reencrypt"])
def test_reflecting_the_user_expression_index_emits_no_warning(app_user_table, keys, command):
    old, new, _ = keys
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        if command == "audit":
            with app_user_table.connect() as conn:
                report = audit(conn, new, fallbacks=(old,))
            expected = {secret_key_id(old): 1}
        else:
            report = reencrypt(
                engine=app_user_table, active_key=new, fallback_keys=(old,), encryption_format=AES_256_GCM
            ).audit
            expected = {secret_key_id(new): 1}

    assert [str(item.message) for item in caught if issubclass(item.category, SAWarning)] == []
    assert report.by_key == expected


def test_reflection_keeps_other_sqlalchemy_warnings(app_user_table, monkeypatch):
    real_table = rotation.Table

    def table_with_warnings(*args, **kwargs):
        warnings.warn("Skipped unsupported reflection of expression-based index ix_other", SAWarning, stacklevel=2)
        warnings.warn("Some other reflection problem", SAWarning, stacklevel=2)
        return real_table(*args, **kwargs)

    monkeypatch.setattr(rotation, "Table", table_with_warnings)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with app_user_table.connect() as conn:
            present = rotation._reflect_present(conn, rotation.LOCATIONS)

    assert [table.name for table, _ in present] == ["user"]
    assert [str(item.message) for item in caught if issubclass(item.category, SAWarning)] == [
        "Some other reflection problem"
    ]


def _postgres_url(raw):
    """Normalize to the psycopg (v3) dialect, as the background-execution real-service fixtures do."""
    if "+psycopg" in raw:
        return raw
    for prefix in ("postgresql+asyncpg://", "postgresql://", "postgres://"):
        if raw.startswith(prefix):
            return raw.replace(prefix, "postgresql+psycopg://", 1)
    return raw


@pytest.fixture
def postgres_engine():
    """An engine whose search path is a fresh schema, dropped afterward, so reruns never collide."""
    raw = os.environ.get("LANGFLOW_TEST_DATABASE_URI")
    if not raw:
        pytest.skip("LANGFLOW_TEST_DATABASE_URI not set")
    url = _postgres_url(raw)
    schema = f"reencrypt_{uuid4().hex[:12]}"
    admin = create_engine(url, hide_parameters=True)
    quoted = admin.dialect.identifier_preparer.quote(schema)
    with admin.begin() as conn:
        conn.exec_driver_sql(f"CREATE SCHEMA {quoted}")
    engine = create_engine(url, hide_parameters=True, connect_args={"options": f"-c search_path={schema}"})
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE variable (id TEXT PRIMARY KEY, type TEXT, value TEXT)"))
            conn.execute(text("CREATE TABLE mcp_server (id TEXT PRIMARY KEY, config JSON)"))
            conn.execute(text("CREATE TABLE job (job_id TEXT PRIMARY KEY, job_metadata JSONB)"))
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.exec_driver_sql(f"DROP SCHEMA {quoted} CASCADE")
        admin.dispose()


def _seed_postgres(engine, key):
    config = {
        "env": {"TOKEN": encrypt_with_key("tökén", key)},
        "headers": {"X-Greeting": "héllo"},
        "name": "sérveur",
    }
    metadata = {
        "request_overrides_format": "fernet-json-v1",
        "request_overrides": encrypt_with_key(OVERRIDES, key),
        "label": "héllo",
    }
    with engine.begin() as conn:
        conn.execute(
            text("INSERT INTO variable VALUES ('v', 'Credential', :value)"),
            {"value": encrypt_with_key("private-v", key)},
        )
        # JSON keeps its input text verbatim, so indentation and raw non-ASCII survive until rewritten.
        conn.execute(
            text("INSERT INTO mcp_server VALUES ('mcp', CAST(:value AS JSON))"),
            {"value": json.dumps(config, ensure_ascii=False, indent=2)},
        )
        conn.execute(
            text("INSERT INTO job VALUES ('job', CAST(:value AS JSONB))"),
            {"value": json.dumps(metadata, ensure_ascii=False)},
        )


@pytest.mark.real_services
def test_reencrypt_postgres_json_and_jsonb_columns(postgres_engine, keys):
    old, new, _ = keys
    engine = postgres_engine
    _seed_postgres(engine, old)
    with engine.connect() as conn:
        types = dict(
            conn.execute(
                text(
                    "SELECT table_name || '.' || column_name, data_type FROM information_schema.columns "
                    "WHERE table_schema = current_schema() AND column_name IN ('config', 'job_metadata')"
                )
            ).all()
        )
        assert "héllo" in conn.execute(text("SELECT CAST(config AS TEXT) FROM mcp_server")).scalar_one()
        assert "héllo" in conn.execute(text("SELECT CAST(job_metadata AS TEXT) FROM job")).scalar_one()
    assert types == {"mcp_server.config": "json", "job.job_metadata": "jsonb"}

    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,), encryption_format=AES_256_GCM)

    # No misses: every compare-and-swap matched the JSON and JSONB text it read.
    assert (report.passes, report.reencrypted, report.misses) == (2, 3, 0)
    assert report.audit.failures == []
    assert report.audit.by_key == {secret_key_id(new): 3}
    assert report.audit.under_fallback == 0
    with engine.connect() as conn:
        config = conn.execute(text("SELECT config FROM mcp_server")).scalar_one()
        job = conn.execute(text("SELECT job_metadata FROM job")).scalar_one()
        variable = conn.execute(text("SELECT value FROM variable")).scalar_one()
    assert config["headers"] == {"X-Greeting": "héllo"}
    assert config["name"] == "sérveur"
    assert decrypt_with_key(config["env"]["TOKEN"], new) == "tökén"
    assert job["label"] == "héllo"
    assert decrypt_with_key(job["request_overrides"], new) == OVERRIDES
    assert decrypt_with_key(variable, new) == "private-v"

    again = reencrypt(engine=engine, active_key=new, fallback_keys=(old,), encryption_format=AES_256_GCM)
    assert (again.passes, again.reencrypted, again.misses) == (1, 0, 0)


@pytest.mark.real_services
def test_reencrypt_postgres_concurrent_jsonb_write_is_a_miss(postgres_engine, keys, monkeypatch):
    old, new, _ = keys
    engine = postgres_engine
    _seed_postgres(engine, old)
    concurrent = {
        "request_overrides_format": "fernet-json-v1",
        "request_overrides": encrypt_with_key(OVERRIDES, new),
        "label": "écrit par l'application",
    }
    raced = []
    original = rotation.encrypt_with_key

    def encrypt_while_the_app_writes(plaintext, key, encryption_format):
        if plaintext == OVERRIDES and not raced:
            raced.append(plaintext)
            write(
                engine,
                "UPDATE job SET job_metadata = CAST(:value AS JSONB)",
                value=json.dumps(concurrent, ensure_ascii=False),
            )
        return original(plaintext, key, encryption_format)

    monkeypatch.setattr(rotation, "encrypt_with_key", encrypt_while_the_app_writes)

    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,), encryption_format=AES_256_GCM)

    assert raced == [OVERRIDES]
    assert (report.reencrypted, report.misses) == (2, 1)
    assert report.audit.under_fallback == 0
    assert scalar(engine, "SELECT job_metadata FROM job") == concurrent
