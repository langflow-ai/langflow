"""The ``secrets audit`` key report, ``secrets key-id``, and ``secrets reencrypt``, run against a real SQLite file."""

import json
import os
import re

import pytest
from cryptography.fernet import Fernet
from langflow.cli.secrets import secrets_app
from langflow.services.auth.keyring import secret_key_id
from langflow.services.secrets.crypto import decrypt_with_key, encrypt_with_key
from sqlalchemy import create_engine, text
from typer.testing import CliRunner

PLAIN_AUDIT_KEYS = {"encrypted", "failures", "plaintext", "rotation_id"}
# Typer colors its usage errors whenever GITHUB_ACTIONS is set, which splits an option name across escape codes.
_ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*m")


def _plain(text: str) -> str:
    return _ANSI_ESCAPE.sub("", text)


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


def run(monkeypatch, keys, *args, active=0, fallbacks=(), command="audit"):
    monkeypatch.setenv("TEST_AUDIT_KEY", keys[active])
    if fallbacks:
        monkeypatch.setenv("TEST_AUDIT_FALLBACKS", ",".join(keys[index] for index in fallbacks))
    else:
        monkeypatch.delenv("TEST_AUDIT_FALLBACKS", raising=False)
    return CliRunner().invoke(
        secrets_app,
        [
            command,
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
        "--expect-fallback-key-id",
        secret_key_id(old),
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
    old, new, stranger = keys
    database(new, stranger)
    result = run(
        monkeypatch,
        keys,
        "--require-active",
        "--expect-active-key-id",
        secret_key_id(new),
        "--expect-fallback-key-id",
        secret_key_id(old),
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
        "--expect-fallback-key-id",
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
    result = run(monkeypatch, keys, "--require-active", "--expect-fallback-key-id", secret_key_id(keys[0]), active=1)
    assert result.exit_code == 2, result.output
    assert "--expect-active-key-id" in _plain(result.output)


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


def stored_values():
    engine = create_engine(os.environ["TEST_AUDIT_DATABASE"])
    try:
        with engine.connect() as conn:
            return conn.execute(text("SELECT id, value FROM variable ORDER BY id")).fetchall()
    finally:
        engine.dispose()


def reencrypt(monkeypatch, keys, *args, active=1, fallbacks=(0,), expect_fallbacks=None):
    """Run ``reencrypt``, expecting the IDs of the configured fallbacks unless ``expect_fallbacks`` names others."""
    expected = fallbacks if expect_fallbacks is None else expect_fallbacks
    expect_args = [arg for index in expected for arg in ("--expect-fallback-key-id", secret_key_id(keys[index]))]
    return run(monkeypatch, keys, *args, *expect_args, active=active, fallbacks=fallbacks, command="reencrypt")


def test_reencrypt_refuses_mismatched_key_id(database, keys, monkeypatch):
    """A process environment still on the stage configuration would move values back under the old key."""
    old, new, _ = keys
    database(old, new)
    before = stored_values()

    result = reencrypt(monkeypatch, keys, "--expect-active-key-id", secret_key_id(new), active=0, fallbacks=(1,))

    assert result.exit_code == 1, result.output
    error = json.loads(result.output)["error"]
    assert secret_key_id(old) in error
    assert secret_key_id(new) in error
    assert old not in result.output
    assert new not in result.output
    assert stored_values() == before


@pytest.mark.parametrize(
    ("stored", "stalled", "exit_code", "under_fallback", "unreadable"),
    [
        ((0, 0, 1), False, 0, 0, []),
        ((0, 2), False, 0, 0, ["1"]),
        ((0, 1), True, 1, 1, []),
    ],
    ids=["all-moved", "only-unreadable-left", "fallback-value-left"],
)
def test_reencrypt_exit_codes(database, keys, monkeypatch, stored, stalled, exit_code, under_fallback, unreadable):
    database(*(keys[index] for index in stored))
    if stalled:
        monkeypatch.setattr("langflow.services.secrets.online._run_pass", lambda *_args, **_kwargs: (0, 0))

    result = reencrypt(monkeypatch, keys, "--expect-active-key-id", secret_key_id(keys[1]))

    assert result.exit_code == exit_code, result.output
    report = json.loads(result.output)["reencrypt"]
    assert set(report) == {"passes", "reencrypted", "misses", "audit"}
    assert report["audit"]["active_key_id"] == secret_key_id(keys[1])
    assert report["audit"]["under_fallback"] == under_fallback
    assert [item["row_id"] for item in report["audit"]["failures"]] == unreadable
    for key in keys:
        assert key not in result.output
    assert "private-" not in result.output


def test_reencrypt_moves_values_and_reports_counts(database, keys, monkeypatch):
    old, new, _ = keys
    database(old, new, old)

    result = reencrypt(monkeypatch, keys, "--expect-active-key-id", secret_key_id(new), "--batch-size", "1")

    assert result.exit_code == 0, result.output
    report = json.loads(result.output)["reencrypt"]
    assert (report["passes"], report["reencrypted"], report["misses"]) == (2, 2, 0)
    assert report["audit"]["by_key"] == {secret_key_id(new): 3}
    assert [decrypt_with_key(value, new) for _, value in stored_values()] == ["private-0", "private-1", "private-2"]


def test_reencrypt_requires_expected_key_id(database, keys, monkeypatch):
    database(keys[0])
    result = reencrypt(monkeypatch, keys)
    assert result.exit_code == 2, result.output
    assert "--expect-active-key-id" in _plain(result.output)


def test_reencrypt_rejects_batch_size_below_1(database, keys, monkeypatch):
    database(keys[0])
    before = stored_values()
    result = reencrypt(monkeypatch, keys, "--expect-active-key-id", secret_key_id(keys[1]), "--batch-size", "0")
    assert result.exit_code == 2, result.output
    assert "--batch-size" in _plain(result.output)
    assert stored_values() == before


def test_reencrypt_refuses_participant_without_online_support(database, keys, monkeypatch):
    class Participant:
        def locations(self, _conn):
            return ()

        def preflight(self):
            pass

        def prepare(self, _conn):
            pass

    database(keys[0])
    before = stored_values()
    monkeypatch.setattr("langflow.cli.secrets.load_participants", lambda: (Participant(),))

    result = reencrypt(monkeypatch, keys, "--expect-active-key-id", secret_key_id(keys[1]))

    assert result.exit_code == 1, result.output
    assert "online re-encryption" in json.loads(result.output)["error"]
    assert stored_values() == before


def test_reencrypt_sanitizes_unexpected_errors(database, keys, monkeypatch):
    database(keys[0])

    def fail(*_args, **_kwargs):
        msg = f"driver detail {keys[1]}"
        raise RuntimeError(msg)

    monkeypatch.setattr("langflow.services.secrets.online._run_pass", fail)

    result = reencrypt(monkeypatch, keys, "--expect-active-key-id", secret_key_id(keys[1]))

    assert result.exit_code == 1, result.output
    assert json.loads(result.output) == {
        "error": "Secret re-encryption failed. Check the database configuration and schema. Re-running it is safe."
    }
    for key in keys:
        assert key not in result.output


@pytest.fixture
def engine_calls(monkeypatch):
    """Record every database engine a command creates; a refusal must come before the first."""
    calls = []
    real = create_engine

    def spy(*args, **kwargs):
        calls.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr("langflow.cli.secrets.create_engine", spy)
    return calls


@pytest.mark.parametrize("fallbacks_value", [None, " , "], ids=["unset", "blank-entries"])
@pytest.mark.parametrize(
    "command",
    [("audit", "--require-active"), ("reencrypt",)],
    ids=["audit-require-active", "reencrypt"],
)
def test_gate_commands_refuse_without_fallback_keys(
    database, keys, monkeypatch, engine_calls, command, fallbacks_value
):
    """Without fallback keys every old-key value looks unreadable, so the gate would pass falsely."""
    old, new, _ = keys
    database(old)
    monkeypatch.setenv("TEST_AUDIT_KEY", new)
    if fallbacks_value is None:
        monkeypatch.delenv("TEST_AUDIT_FALLBACKS", raising=False)
    else:
        monkeypatch.setenv("TEST_AUDIT_FALLBACKS", fallbacks_value)
    before = stored_values()

    result = CliRunner().invoke(
        secrets_app,
        [
            *command,
            "--expect-active-key-id",
            secret_key_id(new),
            "--expect-fallback-key-id",
            secret_key_id(old),
            "--key-env",
            "TEST_AUDIT_KEY",
            "--database-url-env",
            "TEST_AUDIT_DATABASE",
            "--fallback-keys-env",
            "TEST_AUDIT_FALLBACKS",
        ],
    )

    assert result.exit_code == 1, result.output
    error = json.loads(result.output)["error"]
    assert "TEST_AUDIT_FALLBACKS" in error
    assert "no fallback key" in error
    assert engine_calls == []
    assert stored_values() == before
    assert old not in result.output
    assert new not in result.output


def test_reencrypt_checks_key_id_before_fallback_keys(database, keys, monkeypatch, engine_calls):
    database(keys[0])
    result = reencrypt(
        monkeypatch, keys, "--expect-active-key-id", secret_key_id(keys[0]), fallbacks=(), expect_fallbacks=(0,)
    )
    assert result.exit_code == 1, result.output
    assert secret_key_id(keys[1]) in json.loads(result.output)["error"]
    assert engine_calls == []


def test_plain_audit_still_runs_without_fallback_keys(database, keys, monkeypatch, engine_calls):
    database(keys[0])
    result = run(monkeypatch, keys, "--expect-active-key-id", secret_key_id(keys[0]))
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["encrypted"] == 1
    assert len(engine_calls) == 1


@pytest.fixture
def participant_loads(monkeypatch):
    """Record each time a command loads participants; a fallback ID refusal must come before the first."""
    loads = []

    def load():
        loads.append(True)
        return ()

    monkeypatch.setattr("langflow.cli.secrets.load_participants", load)
    return loads


def gate(monkeypatch, keys, command, *expected, fallbacks=(0,)):
    """Run a gate command (``reencrypt`` or ``audit --require-active``) with key 1 active and these expected IDs."""
    args = [arg for index in expected for arg in ("--expect-fallback-key-id", secret_key_id(keys[index]))]
    extra = ("--require-active",) if command == "audit" else ()
    return run(
        monkeypatch,
        keys,
        *extra,
        "--expect-active-key-id",
        secret_key_id(keys[1]),
        *args,
        active=1,
        fallbacks=fallbacks,
        command=command,
    )


@pytest.mark.parametrize("command", ["reencrypt", "audit"])
def test_gate_runs_when_fallback_key_ids_match(database, keys, monkeypatch, command):
    database(keys[1], keys[0])
    result = gate(monkeypatch, keys, command, 0)
    assert result.exit_code == (0 if command == "reencrypt" else 1), result.output
    assert "error" not in json.loads(result.output)


@pytest.mark.parametrize("command", ["reencrypt", "audit"])
def test_gate_accepts_fallback_key_ids_in_any_order(database, keys, monkeypatch, command):
    database(keys[1])
    result = gate(monkeypatch, keys, command, 2, 0, fallbacks=(0, 2))
    assert result.exit_code == 0, result.output
    assert "error" not in json.loads(result.output)


@pytest.mark.parametrize("command", ["reencrypt", "audit"])
@pytest.mark.parametrize(
    ("fallbacks", "expected"),
    [((0,), (2,)), ((0, 2), (0,)), ((0,), (0, 2))],
    ids=["mismatched", "configured-key-not-expected", "expected-key-not-configured"],
)
def test_gate_refuses_fallback_key_ids_that_differ(
    database, keys, monkeypatch, engine_calls, participant_loads, command, fallbacks, expected
):
    """A fallback list that differs from the expected one, even by one key, is refused before any database access."""
    database(keys[0], keys[2])
    before = stored_values()

    result = gate(monkeypatch, keys, command, *expected, fallbacks=fallbacks)

    assert result.exit_code == 1, result.output
    error = json.loads(result.output)["error"]
    for index in {*fallbacks, *expected}:
        assert secret_key_id(keys[index]) in error
    assert "--fallback-keys-env" in error
    assert engine_calls == []
    assert participant_loads == []
    assert stored_values() == before
    for key in keys:
        assert key not in result.output


@pytest.mark.parametrize("command", ["reencrypt", "audit"])
def test_gate_requires_expected_fallback_key_id(database, keys, monkeypatch, engine_calls, command):
    database(keys[0])
    result = gate(monkeypatch, keys, command)
    assert result.exit_code == 2, result.output
    assert "--expect-fallback-key-id" in _plain(result.output)
    assert engine_calls == []


@pytest.mark.parametrize("command", ["reencrypt", "audit"])
def test_gate_checks_active_key_id_before_fallback_key_ids(database, keys, monkeypatch, engine_calls, command):
    database(keys[0])
    extra = ("--require-active",) if command == "audit" else ()
    result = run(
        monkeypatch,
        keys,
        *extra,
        "--expect-active-key-id",
        secret_key_id(keys[2]),
        "--expect-fallback-key-id",
        secret_key_id(keys[2]),
        active=1,
        fallbacks=(0,),
        command=command,
    )
    assert result.exit_code == 1, result.output
    assert secret_key_id(keys[1]) in json.loads(result.output)["error"]
    assert engine_calls == []


def test_gate_checks_fallback_keys_are_usable_before_their_ids(database, keys, monkeypatch, engine_calls):
    database(keys[0])
    result = run(
        monkeypatch,
        keys,
        "--expect-active-key-id",
        secret_key_id(keys[0]),
        "--expect-fallback-key-id",
        secret_key_id(keys[2]),
        active=0,
        fallbacks=(1, 0),
        command="reencrypt",
    )
    assert result.exit_code == 1, result.output
    assert "fallback 2" in json.loads(result.output)["error"]
    assert engine_calls == []


def test_plain_audit_runs_without_expected_fallback_key_ids(database, keys, monkeypatch):
    database(keys[1], keys[0])
    result = run(monkeypatch, keys, active=1, fallbacks=(0,))
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["under_fallback"] == 1


@pytest.mark.parametrize(("expected", "exit_code"), [(0, 0), (2, 1)], ids=["matching", "mismatched"])
def test_plain_audit_checks_expected_fallback_key_ids_when_given(database, keys, monkeypatch, expected, exit_code):
    database(keys[1], keys[0])
    result = run(monkeypatch, keys, "--expect-fallback-key-id", secret_key_id(keys[expected]), active=1, fallbacks=(0,))
    assert result.exit_code == exit_code, result.output
    payload = json.loads(result.output)
    if exit_code:
        assert secret_key_id(keys[2]) in payload["error"]
    else:
        assert payload["under_fallback"] == 1


def test_sign_out_all_prints_count_and_sets_new_versions(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'users.db'}"
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text('CREATE TABLE "user" (id TEXT PRIMARY KEY, session_version VARCHAR(64))'))
        conn.execute(text("INSERT INTO \"user\" VALUES ('a', NULL), ('b', 'old')"))
    monkeypatch.setenv("TEST_AUDIT_DATABASE", url)

    result = CliRunner().invoke(secrets_app, ["sign-out-all", "--database-url-env", "TEST_AUDIT_DATABASE"])

    assert result.exit_code == 0, result.output
    assert result.output.strip() == '{"users_signed_out": 2}'
    with engine.connect() as conn:
        versions = [row[0] for row in conn.execute(text('SELECT session_version FROM "user"'))]
    engine.dispose()
    assert len(set(versions)) == 2
    assert all(version not in (None, "old") and version not in result.output for version in versions)


def test_sign_out_all_sanitizes_unexpected_errors(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'empty.db'}"  # no user table, so the update fails inside the driver
    monkeypatch.setenv("TEST_AUDIT_DATABASE", url)

    result = CliRunner().invoke(secrets_app, ["sign-out-all", "--database-url-env", "TEST_AUDIT_DATABASE"])

    assert result.exit_code == 1
    assert json.loads(result.output) == {"error": "Sign-out failed. Check the database configuration and schema."}
    assert "empty.db" not in result.output
