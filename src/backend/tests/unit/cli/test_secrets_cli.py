"""The ``secrets audit`` key report and ``secrets key-id``, run against a real SQLite file."""

import json

import pytest
from cryptography.fernet import Fernet
from langflow.cli.secrets import secrets_app
from langflow.services.auth.keyring import secret_key_id
from langflow.services.secrets.crypto import encrypt_with_key
from sqlalchemy import create_engine, text
from typer.testing import CliRunner

PLAIN_AUDIT_KEYS = {"encrypted", "failures", "plaintext", "rotation_id"}


@pytest.fixture(autouse=True)
def _no_participants(monkeypatch):
    monkeypatch.setattr("langflow.cli.secrets.load_participants", lambda: ())


@pytest.fixture
def keys():
    return Fernet.generate_key().decode(), Fernet.generate_key().decode(), Fernet.generate_key().decode()


@pytest.fixture
def database(tmp_path, monkeypatch):
    """A database whose values are written by ``store``; the URL is exported for the CLI."""
    url = f"sqlite:///{tmp_path / 'live.db'}"
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE variable (id TEXT PRIMARY KEY, type TEXT, value TEXT)"))

    def store(*values_by_key: str) -> None:
        with engine.begin() as conn:
            for index, key in enumerate(values_by_key):
                conn.execute(
                    text("INSERT INTO variable VALUES (:id, 'Credential', :value)"),
                    {"id": str(index), "value": encrypt_with_key(f"private-{index}", key)},
                )

    monkeypatch.setenv("TEST_AUDIT_DATABASE", url)
    yield store
    engine.dispose()


def run(monkeypatch, keys, *args, active=0, fallbacks=()):
    monkeypatch.setenv("TEST_AUDIT_KEY", keys[active])
    if fallbacks:
        monkeypatch.setenv("TEST_AUDIT_FALLBACKS", ",".join(keys[index] for index in fallbacks))
    else:
        monkeypatch.delenv("TEST_AUDIT_FALLBACKS", raising=False)
    return CliRunner().invoke(
        secrets_app,
        [
            "audit",
            "--key-env",
            "TEST_AUDIT_KEY",
            "--database-url-env",
            "TEST_AUDIT_DATABASE",
            "--fallback-keys-env",
            "TEST_AUDIT_FALLBACKS",
            *args,
        ],
    )


def test_require_active_exits_1_while_values_under_fallback(database, keys, monkeypatch):
    old, new, _ = keys
    database(new, old, old)
    result = run(
        monkeypatch,
        keys,
        "--require-active",
        "--expect-active-key-id",
        secret_key_id(new),
        active=1,
        fallbacks=(0,),
    )
    assert result.exit_code == 1, result.output
    report = json.loads(result.output)
    assert report["active_key_id"] == secret_key_id(new)
    assert report["by_key"] == {secret_key_id(new): 1, secret_key_id(old): 2}
    assert report["under_fallback"] == 2
    assert old not in result.output
    assert new not in result.output


def test_require_active_exits_0_with_only_unreadable_values(database, keys, monkeypatch):
    _, new, stranger = keys
    database(new, stranger)
    result = run(
        monkeypatch,
        keys,
        "--require-active",
        "--expect-active-key-id",
        secret_key_id(new),
        active=1,
        fallbacks=(0,),
    )
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["under_fallback"] == 0
    assert [(item["table"], item["row_id"]) for item in report["failures"]] == [("variable", "1")]


def test_require_active_refuses_mismatched_key_id(tmp_path, keys, monkeypatch):
    old, new, _ = keys
    missing = tmp_path / "absent" / "live.db"
    monkeypatch.setenv("TEST_AUDIT_DATABASE", f"sqlite:///{missing}")
    result = run(
        monkeypatch,
        keys,
        "--require-active",
        "--expect-active-key-id",
        secret_key_id(old),
        active=1,
        fallbacks=(0,),
    )
    assert result.exit_code == 1, result.output
    error = json.loads(result.output)["error"]
    assert secret_key_id(old) in error
    assert secret_key_id(new) in error
    assert old not in result.output
    assert new not in result.output
    assert not missing.exists()


def test_expected_key_id_is_checked_without_require_active(database, keys, monkeypatch):
    database(keys[1])
    result = run(monkeypatch, keys, "--expect-active-key-id", secret_key_id(keys[0]), active=1)
    assert result.exit_code == 1, result.output
    assert secret_key_id(keys[0]) in json.loads(result.output)["error"]


def test_require_active_requires_expected_key_id(database, keys, monkeypatch):
    database(keys[1])
    result = run(monkeypatch, keys, "--require-active", active=1)
    assert result.exit_code == 2, result.output


def test_plain_audit_still_exits_1_on_unreadable(database, keys, monkeypatch):
    _, new, stranger = keys
    database(new, stranger)
    result = run(monkeypatch, keys, active=1)
    assert result.exit_code == 1, result.output
    report = json.loads(result.output)
    assert set(report) == PLAIN_AUDIT_KEYS
    assert [item["row_id"] for item in report["failures"]] == ["1"]


def test_plain_audit_output_has_no_key_report(database, keys, monkeypatch):
    database(keys[0])
    result = run(monkeypatch, keys)
    assert result.exit_code == 0, result.output
    assert set(json.loads(result.output)) == PLAIN_AUDIT_KEYS


def test_audit_with_fallbacks_reports_keys_and_exits_by_unreadable(database, keys, monkeypatch):
    old, new, _ = keys
    database(new, old)
    result = run(monkeypatch, keys, active=1, fallbacks=(0,))
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["under_fallback"] == 1
    assert report["by_key"] == {secret_key_id(new): 1, secret_key_id(old): 1}


@pytest.mark.parametrize(
    ("fallback_value", "position"),
    [("same", 2), ("unusable", 1)],
)
def test_unusable_fallback_is_refused_by_position(database, keys, monkeypatch, fallback_value, position):
    database(keys[0])
    unusable = "not-a-fernet-key-" * 3
    entries = {"same": [keys[1], keys[0]], "unusable": [unusable, keys[1]]}[fallback_value]
    monkeypatch.setenv("TEST_AUDIT_KEY", keys[0])
    monkeypatch.setenv("TEST_AUDIT_FALLBACKS", ",".join(entries))
    result = CliRunner().invoke(
        secrets_app,
        [
            "audit",
            "--key-env",
            "TEST_AUDIT_KEY",
            "--database-url-env",
            "TEST_AUDIT_DATABASE",
            "--fallback-keys-env",
            "TEST_AUDIT_FALLBACKS",
        ],
    )
    assert result.exit_code == 1, result.output
    assert f"fallback {position}" in json.loads(result.output)["error"]
    for secret in (*entries, unusable, keys[0]):
        assert secret not in result.output


def test_key_id_prints_keyring_id(keys, monkeypatch):
    monkeypatch.setenv("TEST_AUDIT_KEY", keys[0])
    result = CliRunner().invoke(secrets_app, ["key-id", "--key-env", "TEST_AUDIT_KEY"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {"key_id": secret_key_id(keys[0])}
    assert keys[0] not in result.output


def test_key_id_refuses_unset_key(monkeypatch):
    monkeypatch.delenv("TEST_AUDIT_KEY", raising=False)
    result = CliRunner().invoke(secrets_app, ["key-id", "--key-env", "TEST_AUDIT_KEY"])
    assert result.exit_code == 1, result.output
    assert "error" in json.loads(result.output)
