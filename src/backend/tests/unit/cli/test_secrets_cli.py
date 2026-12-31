"""The ``secrets`` commands' key and format reports, refusals, and exit codes, run against a real SQLite file."""

import hashlib
import json
import os
import re

import pytest
from cryptography.fernet import Fernet
from langflow.cli.secrets import secrets_app
from langflow.services.auth.keyring import secret_key_id
from langflow.services.secrets.crypto import decrypt_with_key, encrypt_sso_secret_with_key, encrypt_with_key
from langflow.services.secrets.formats import AES_256_GCM, FERNET, value_format
from sqlalchemy import create_engine, text
from typer.testing import CliRunner

PLAIN_AUDIT_KEYS = {"encrypted", "failures", "plaintext", "rotation_id", "by_format", "missing_key_ids"}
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
        conn.execute(text('CREATE TABLE "user" (id TEXT PRIMARY KEY, store_api_key TEXT)'))
        conn.execute(text("CREATE TABLE variable (id TEXT PRIMARY KEY, type TEXT, value TEXT)"))

    def store(*values_by_key: str, encryption_format: str = AES_256_GCM) -> None:
        """Add one credential per key in ``encryption_format``, numbered on from the rows already stored."""
        with engine.begin() as conn:
            start = conn.execute(text("SELECT COUNT(*) FROM variable")).scalar_one()
            for index, key in enumerate(values_by_key, start):
                conn.execute(
                    text("INSERT INTO variable VALUES (:id, 'Credential', :value)"),
                    {"id": str(index), "value": encrypt_with_key(f"private-{index}", key, encryption_format)},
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


def test_require_active_exits_1_with_only_unreadable_values(database, keys, monkeypatch):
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
    assert result.exit_code == 1, result.output
    report = json.loads(result.output)
    assert report["under_fallback"] == 0
    assert [(item["table"], item["row_id"]) for item in report["failures"]] == [("variable", "1")]


@pytest.mark.parametrize("option", ["--expect-active-key-id", "--expect-fallback-key-id"])
def test_key_material_instead_of_an_id_is_never_echoed(database, keys, monkeypatch, option):
    database(keys[0])
    result = run(monkeypatch, keys, option, keys[1], active=1, fallbacks=(0,))
    assert result.exit_code == 1
    assert "hexadecimal key ID" in json.loads(result.output)["error"]
    assert keys[1] not in result.output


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


def execute(statement, **params):
    """Run one statement against the exported database, in its own transaction."""
    engine = create_engine(os.environ["TEST_AUDIT_DATABASE"])
    try:
        with engine.begin() as conn:
            conn.execute(text(statement), params)
    finally:
        engine.dispose()


def reencrypt(
    monkeypatch, keys, *args, active=1, fallbacks=(0,), expect_fallbacks=None, encryption_format="aes-256-gcm"
):
    """Run ``reencrypt``, expecting the IDs of the configured fallbacks unless ``expect_fallbacks`` names others.

    The target format defaults to the one ``database`` writes, so a run only moves keys. ``None`` omits the option.
    """
    expected = fallbacks if expect_fallbacks is None else expect_fallbacks
    expect_args = [arg for index in expected for arg in ("--expect-fallback-key-id", secret_key_id(keys[index]))]
    format_args = ["--encryption-format", encryption_format] if encryption_format else []
    return run(
        monkeypatch, keys, *args, *expect_args, *format_args, active=active, fallbacks=fallbacks, command="reencrypt"
    )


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
    ("stored", "stalled", "args", "exit_code", "under_fallback", "unreadable"),
    [
        ((0, 0, 1), False, (), 0, 0, []),
        # Key 2 is in neither keyring, so its lf:v2: value names a missing key ID and needs the flag.
        ((0, 2), False, ("--allow-missing-key-ids",), 1, 0, ["1"]),
        ((0, 1), True, (), 1, 1, []),
    ],
    ids=["all-moved", "only-unreadable-left", "fallback-value-left"],
)
def test_reencrypt_exit_codes(
    database, keys, monkeypatch, stored, stalled, args, exit_code, under_fallback, unreadable
):
    database(*(keys[index] for index in stored))
    if stalled:
        monkeypatch.setattr("langflow.services.secrets.online._run_pass", lambda *_args, **_kwargs: (0, 0))

    result = reencrypt(monkeypatch, keys, "--expect-active-key-id", secret_key_id(keys[1]), *args)

    assert result.exit_code == exit_code, result.output
    report = json.loads(result.output)["reencrypt"]
    assert set(report) == {"passes", "reencrypted", "misses", "encryption_format", "audit"}
    assert report["encryption_format"] == "aes-256-gcm"
    assert report["audit"]["active_key_id"] == secret_key_id(keys[1])
    assert report["audit"]["under_fallback"] == under_fallback
    assert [item["row_id"] for item in report["audit"]["failures"]] == unreadable
    for key in keys:
        assert key not in result.output
    assert "private-" not in result.output


def _assert_missing_key_id_refusal(result, missing_key_id: str, keys) -> None:
    assert result.exit_code == 1, result.output
    output = json.loads(result.output)
    assert missing_key_id in output["error"]
    assert "--allow-missing-key-ids" in output["error"]
    assert output["report"]["missing_key_ids"] == {missing_key_id: 1}
    for key in keys:
        assert key.strip() not in result.output
    assert "private-" not in result.output


def test_reencrypt_refuses_values_under_a_key_id_it_lacks(database, keys, monkeypatch):
    """Values written under a key with a trailing newline; the same key without it is the fallback."""
    old, new, _ = keys
    database(old + "\n")
    before = stored_values()

    result = reencrypt(monkeypatch, keys, "--expect-active-key-id", secret_key_id(new), active=1, fallbacks=(0,))

    _assert_missing_key_id_refusal(result, secret_key_id(old + "\n"), keys)
    assert stored_values() == before


def test_reencrypt_refuses_a_shell_key_that_differs_by_a_newline(database, keys, monkeypatch):
    """Fernet opens the processes' values with the shell's key; their one lf:v2: value shows the strings differ."""
    old, _, _ = keys
    database(old + "\n", old + "\n", encryption_format=FERNET)
    database(old + "\n")
    before = stored_values()

    result = reencrypt(
        monkeypatch, keys, "--expect-active-key-id", secret_key_id(old), "--no-fallback-keys", active=0, fallbacks=()
    )

    _assert_missing_key_id_refusal(result, secret_key_id(old + "\n"), keys)
    assert stored_values() == before


def test_reencrypt_with_allow_missing_key_ids_goes_on_and_reports_them(database, keys, monkeypatch):
    old, new, stranger = keys
    database(old, stranger)

    result = reencrypt(
        monkeypatch, keys, "--expect-active-key-id", secret_key_id(new), "--allow-missing-key-ids", active=1
    )

    assert result.exit_code == 1, result.output
    report = json.loads(result.output)["reencrypt"]
    assert report["reencrypted"] == 1
    assert report["audit"]["missing_key_ids"] == {secret_key_id(stranger): 1}
    assert decrypt_with_key(stored_values()[0][1], new) == "private-0"


def test_allow_missing_key_ids_is_never_read_from_the_environment(database, keys, monkeypatch):
    old, new, stranger = keys
    database(old, stranger)
    before = stored_values()
    for name in ("LANGFLOW_ALLOW_MISSING_KEY_IDS", "ALLOW_MISSING_KEY_IDS"):
        monkeypatch.setenv(name, "true")

    result = reencrypt(monkeypatch, keys, "--expect-active-key-id", secret_key_id(new), active=1)

    _assert_missing_key_id_refusal(result, secret_key_id(stranger), keys)
    assert stored_values() == before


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
    [("audit", "--require-active"), ("reencrypt", "--encryption-format", "aes-256-gcm")],
    ids=["audit-require-active", "reencrypt"],
)
def test_gate_commands_refuse_without_fallback_keys(
    database, keys, monkeypatch, engine_calls, command, fallbacks_value
):
    """A rotation needs the old keys to identify values still encrypted with them."""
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
    extra = ("--require-active",) if command == "audit" else ("--encryption-format", "aes-256-gcm")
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
@pytest.mark.parametrize("target", ["missing", "empty", "unrelated"])
def test_gate_refuses_a_non_langflow_database(tmp_path, keys, monkeypatch, command, target):
    path = tmp_path / "wrong.db"
    monkeypatch.setenv("TEST_AUDIT_DATABASE", f"sqlite:///{path}")
    if target == "empty":
        path.touch()
    elif target == "unrelated":
        execute("CREATE TABLE variable (id TEXT PRIMARY KEY, type TEXT, value TEXT)")
        execute("INSERT INTO variable VALUES ('1', 'Credential', :value)", value=encrypt_with_key("private", keys[0]))
    before = path.read_bytes() if path.exists() else None

    result = gate(monkeypatch, keys, command, 0)

    assert result.exit_code == 1, result.output
    assert "error" in json.loads(result.output)
    assert str(path) not in result.output
    assert (path.read_bytes() if path.exists() else None) == before


def test_format_audit_refuses_a_missing_sqlite_uri(tmp_path, keys, monkeypatch):
    path = tmp_path / "not there.db"
    monkeypatch.setenv("TEST_AUDIT_DATABASE", f"sqlite:///{path.as_uri()}?mode=rwc&uri=true")

    result = run(monkeypatch, keys, "--require-format", AES_256_GCM)

    assert result.exit_code == 1, result.output
    assert not path.exists()


def test_gate_preserves_a_read_only_sqlite_uri(database, tmp_path, keys, monkeypatch):
    database(keys[0])
    path = tmp_path / "read only.db"
    path.write_bytes((tmp_path / "live.db").read_bytes())
    monkeypatch.setenv("TEST_AUDIT_DATABASE", f"sqlite:///{path.as_uri()}?mode=ro&uri=true")

    result = gate(monkeypatch, keys, "audit", 0)
    assert json.loads(result.output)["under_fallback"] == 1
    assert gate(monkeypatch, keys, "reencrypt", 0).exit_code == 1
    assert path.read_bytes() == (tmp_path / "live.db").read_bytes()


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize("command", ["reencrypt", "audit"])
def test_gate_accepts_an_empty_langflow_database(keys, monkeypatch, command):
    result = gate(monkeypatch, keys, command, 0)

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    report = payload["reencrypt"]["audit"] if command == "reencrypt" else payload
    assert report["encrypted"] == 0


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
    extra = ("--require-active",) if command == "audit" else ("--encryption-format", "aes-256-gcm")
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
        "--encryption-format",
        "aes-256-gcm",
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


def test_reencrypt_refuses_without_encryption_format(database, keys, monkeypatch, engine_calls):
    """The target format has no default and never follows the environment, so a run from the wrong shell stops."""
    database(keys[0])
    before = stored_values()
    monkeypatch.setenv("LANGFLOW_SECRET_KEY_MODE", "legacy")

    result = reencrypt(monkeypatch, keys, "--expect-active-key-id", secret_key_id(keys[1]), encryption_format=None)

    assert result.exit_code == 2, result.output
    assert "--encryption-format" in _plain(result.output)
    assert engine_calls == []
    assert stored_values() == before


@pytest.mark.parametrize("choice", ["neither", "both"])
def test_reencrypt_requires_exactly_one_fallback_choice(database, keys, monkeypatch, engine_calls, choice):
    database(keys[0])
    before = stored_values()
    no_fallback_keys = ("--no-fallback-keys",) if choice == "both" else ()

    result = reencrypt(
        monkeypatch,
        keys,
        "--expect-active-key-id",
        secret_key_id(keys[1]),
        *no_fallback_keys,
        expect_fallbacks=(0,) if choice == "both" else (),
    )

    assert result.exit_code == 2, result.output
    output = _plain(result.output)
    assert "No such option" not in output
    assert "--expect-fallback-key-id" in output
    assert "--no-fallback-keys" in output
    assert engine_calls == []
    assert stored_values() == before


@pytest.mark.parametrize("listed", ["usable", "unusable"])
def test_reencrypt_no_fallback_keys_refuses_when_the_variable_lists_a_key(
    database, keys, monkeypatch, engine_calls, listed
):
    """--no-fallback-keys says no rotation is in progress, so a listed fallback key means the wrong environment."""
    database(keys[1])
    before = stored_values()
    entry = keys[0] if listed == "usable" else "not-a-fernet-key-" * 3

    result = reencrypt(
        monkeypatch,
        (entry, *keys[1:]),
        "--expect-active-key-id",
        secret_key_id(keys[1]),
        "--no-fallback-keys",
        expect_fallbacks=(),
    )

    assert result.exit_code == 1, result.output
    error = json.loads(result.output)["error"]
    assert "TEST_AUDIT_FALLBACKS" in error
    assert "--no-fallback-keys" in error
    for secret in (entry, *keys):
        assert secret not in result.output
    assert engine_calls == []
    assert stored_values() == before


@pytest.mark.parametrize(
    ("stalled", "exit_code"), [(False, 0), (True, 1)], ids=["converted", "values-left-in-the-other-format"]
)
def test_reencrypt_exit_code_counts_off_format_values(database, keys, monkeypatch, stalled, exit_code):
    """With no value under a fallback key, a value still in the other format fails the run on its own."""
    _, new, _ = keys
    database(new, new)
    if stalled:
        monkeypatch.setattr("langflow.services.secrets.online._run_pass", lambda *_args, **_kwargs: (0, 0))

    result = reencrypt(
        monkeypatch,
        keys,
        "--expect-active-key-id",
        secret_key_id(new),
        "--no-fallback-keys",
        fallbacks=(),
        encryption_format="fernet",
    )

    assert result.exit_code == exit_code, result.output
    report = json.loads(result.output)["reencrypt"]
    assert report["encryption_format"] == "fernet"
    assert report["audit"]["under_fallback"] == 0
    left = AES_256_GCM if stalled else FERNET
    assert report["audit"]["by_format"] == {left: 2}
    assert [value_format(value) for _, value in stored_values()] == [left, left]


@pytest.mark.parametrize("fallbacks", [(), (0,)], ids=["no-fallback-key", "fallback-key"])
def test_audit_always_reports_by_format_and_missing_key_ids(database, keys, monkeypatch, fallbacks):
    _, new, stranger = keys
    database(new)
    database(new, encryption_format=FERNET)
    database(stranger)

    result = run(monkeypatch, keys, active=1, fallbacks=fallbacks)

    # The stranger's value is unreadable, which fails a plain audit.
    assert result.exit_code == 1, result.output
    report = json.loads(result.output)
    assert report["by_format"] == {AES_256_GCM: 1, FERNET: 1}
    assert report["missing_key_ids"] == {secret_key_id(stranger): 1}
    assert [item["row_id"] for item in report["failures"]] == ["2"]


@pytest.mark.parametrize("fmt", ["aes-256-gcm", "fernet"])
def test_audit_require_format_exit_codes(database, keys, monkeypatch, fmt):
    """0 while every value is in the required format, and 1 once one value is in the other."""
    other = FERNET if fmt == AES_256_GCM else AES_256_GCM
    database(keys[0], keys[0], encryption_format=fmt)

    clean = run(monkeypatch, keys, "--require-format", fmt)
    database(keys[0], encryption_format=other)
    mixed = run(monkeypatch, keys, "--require-format", fmt)

    assert clean.exit_code == 0, clean.output
    assert json.loads(clean.output)["by_format"] == {fmt: 2}
    assert mixed.exit_code == 1, mixed.output
    report = json.loads(mixed.output)
    assert report["by_format"] == {fmt: 2, other: 1}
    assert report["failures"] == []


@pytest.mark.parametrize("fmt", ["aes-256-gcm", "fernet"])
def test_audit_require_format_ignores_sso_values(database, keys, monkeypatch, fmt):
    database(keys[0], encryption_format=fmt)
    execute("CREATE TABLE sso_config (id TEXT PRIMARY KEY, client_secret_encrypted TEXT)")
    execute("INSERT INTO sso_config VALUES ('sso', :value)", value=encrypt_sso_secret_with_key("private-sso", keys[0]))

    result = run(monkeypatch, keys, "--require-format", fmt)

    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["by_format"] == {fmt: 1, "sso-aes-256-gcm": 1}


@pytest.mark.parametrize(
    ("stored", "exit_code"),
    [
        (((1, AES_256_GCM),), 0),
        (((1, AES_256_GCM), (0, AES_256_GCM)), 1),
        (((1, AES_256_GCM), (1, FERNET)), 1),
        (((1, AES_256_GCM), (2, AES_256_GCM)), 1),
    ],
    ids=["both-pass", "under-fallback", "other-format", "only-unreadable"],
)
def test_audit_require_format_with_require_active_needs_both(database, keys, monkeypatch, stored, exit_code):
    """An unreadable value fails the audit even when both options are set."""
    for index, encryption_format in stored:
        database(keys[index], encryption_format=encryption_format)

    result = run(
        monkeypatch,
        keys,
        "--require-active",
        "--require-format",
        "aes-256-gcm",
        "--expect-active-key-id",
        secret_key_id(keys[1]),
        "--expect-fallback-key-id",
        secret_key_id(keys[0]),
        active=1,
        fallbacks=(0,),
    )

    assert result.exit_code == exit_code, result.output
    assert "error" not in json.loads(result.output)


def run_rotate(monkeypatch, tmp_path, old, new, *args):
    """Run the offline ``rotate`` from ``old`` to ``new`` on the ``database`` fixture's file, with a fresh backup."""
    execute(
        "CREATE TABLE IF NOT EXISTS secret_rotation (id TEXT PRIMARY KEY, instance_uid TEXT, "
        "old_fingerprint TEXT, new_fingerprint TEXT, backup_sha256 TEXT, rotated_values INTEGER, "
        "completed_at DATETIME)"
    )
    backup = tmp_path / "backup.db"
    backup.write_bytes((tmp_path / "live.db").read_bytes())
    monkeypatch.setenv("TEST_ROTATE_OLD", old)
    monkeypatch.setenv("TEST_ROTATE_NEW", new)
    return CliRunner().invoke(
        secrets_app,
        [
            "rotate",
            "--old-key-env",
            "TEST_ROTATE_OLD",
            "--new-key-env",
            "TEST_ROTATE_NEW",
            "--database-url-env",
            "TEST_AUDIT_DATABASE",
            "--writers-stopped",
            "--backup-file",
            str(backup),
            "--backup-sha256",
            hashlib.sha256(backup.read_bytes()).hexdigest(),
            *args,
        ],
    )


@pytest.mark.parametrize("fmt", [None, "aes-256-gcm", "fernet"])
def test_rotate_passes_encryption_format(database, keys, monkeypatch, tmp_path, fmt):
    """Without --encryption-format each value keeps its format; with it, every value is written in that format."""
    old, new, _ = keys
    database(old)
    database(old, encryption_format=FERNET)

    result = run_rotate(monkeypatch, tmp_path, old, new, *(("--encryption-format", fmt) if fmt else ()))

    assert result.exit_code == 0, result.output
    values = [value for _, value in stored_values()]
    assert [value_format(value) for value in values] == ([AES_256_GCM, FERNET] if fmt is None else [fmt, fmt])
    assert [decrypt_with_key(value, new) for value in values] == ["private-0", "private-1"]


_SIGN_IN_AGAIN = "HS256 sessions must log in again after activation"
_SESSIONS_CONTINUE = "Sessions continue after activation: LANGFLOW_TOKEN_SIGNING_KEY signs tokens, not the secret key."


@pytest.mark.parametrize(
    ("signing_key", "algorithm", "sessions"),
    [
        (None, None, _SIGN_IN_AGAIN),
        # A blank token-signing key is not set, so the secret key still signs tokens.
        (" \n", "HS256", _SIGN_IN_AGAIN),
        # RS256 ignores the token-signing key, so the line is the one it was before.
        ("signing", "RS256", _SIGN_IN_AGAIN),
        ("signing", None, _SESSIONS_CONTINUE),
        ("signing", "HS256", _SESSIONS_CONTINUE),
    ],
    ids=["no-signing-key", "blank-signing-key", "rs256", "signing-key", "signing-key-hs256"],
)
def test_rotate_says_sessions_end_only_when_the_secret_key_signs_tokens(
    database, keys, monkeypatch, tmp_path, signing_key, algorithm, sessions
):
    old, new, signing = keys
    database(old)
    for name, value in (("LANGFLOW_TOKEN_SIGNING_KEY", signing_key), ("LANGFLOW_ALGORITHM", algorithm)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, signing if value == "signing" else value)

    result = run_rotate(monkeypatch, tmp_path, old, new)

    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["sessions"] == sessions
    assert signing not in result.output


def test_no_command_output_contains_a_key_or_value(database, keys, monkeypatch, tmp_path):
    """The new options print no key, stored value, or plaintext, whether a command passes, fails, or refuses."""
    old, new, stranger = keys
    database(new, old)
    database(new, encryption_format=FERNET)
    seen = {value for _, value in stored_values()}
    gate_ids = ("--expect-active-key-id", secret_key_id(new), "--expect-fallback-key-id", secret_key_id(old))
    commands = [
        lambda: run(monkeypatch, keys, "--require-format", "aes-256-gcm", active=1, fallbacks=(0,)),
        lambda: run(
            monkeypatch, keys, "--require-active", "--require-format", "fernet", *gate_ids, active=1, fallbacks=(0,)
        ),
        # Refused: the fallback variable still lists the old key.
        lambda: reencrypt(
            monkeypatch,
            keys,
            "--expect-active-key-id",
            secret_key_id(new),
            "--no-fallback-keys",
            expect_fallbacks=(),
            encryption_format="aes-256-gcm",
        ),
        lambda: reencrypt(monkeypatch, keys, "--expect-active-key-id", secret_key_id(new), encryption_format="fernet"),
        lambda: reencrypt(
            monkeypatch,
            keys,
            "--expect-active-key-id",
            secret_key_id(new),
            "--no-fallback-keys",
            fallbacks=(),
            encryption_format="aes-256-gcm",
        ),
        lambda: run_rotate(monkeypatch, tmp_path, new, stranger, "--encryption-format", "fernet"),
    ]
    results = []
    for command in commands:
        results.append(command())
        seen.update(value for _, value in stored_values())

    assert [result.exit_code for result in results] == [1, 1, 1, 0, 0, 0], [result.output for result in results]
    for result in results:
        for secret in (*keys, *seen):
            assert secret not in result.output
        assert "private-" not in result.output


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
