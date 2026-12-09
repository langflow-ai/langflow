"""Online re-encryption moves fallback-key values to the active key and never overwrites a concurrent write."""

import json
import os
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from langflow.services.auth.keyring import secret_key_id
from langflow.services.secrets import online
from langflow.services.secrets.crypto import decrypt_sso_secret_with_key, decrypt_with_key, encrypt_with_key
from langflow.services.secrets.online import reencrypt
from langflow.services.secrets.rotation import RotationError, SecretLocation, audit
from sqlalchemy import JSON, MetaData, Table, Text, cast, create_engine, inspect, select, text

OVERRIDES = '{"version":1,"overrides":{"globals":{"secret":"x"}}}'


@pytest.fixture
def keys():
    """The old key (now a fallback), the new active key, and a stranger key that is neither."""
    return Fernet.generate_key().decode(), Fernet.generate_key().decode(), Fernet.generate_key().decode()


@pytest.fixture
def engine(tmp_path, keys, seeded_engine):
    """The seeded database, every value written under the old key."""
    return seeded_engine(tmp_path, keys[0])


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

    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,), batch_size=batch_size)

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


def test_reencrypt_twice_changes_nothing(engine, keys):
    old, new, _ = keys
    reencrypt(engine=engine, active_key=new, fallback_keys=(old,))
    first = snapshot(engine)

    second = reencrypt(engine=engine, active_key=new, fallback_keys=(old,))

    assert (second.passes, second.reencrypted, second.misses) == (1, 0, 0)
    assert second.audit.under_fallback == 0
    assert snapshot(engine) == first


def test_reencrypt_reports_and_keeps_unreadable_values(engine, keys):
    old, new, stranger = keys
    stray = encrypt_with_key("private-stray", stranger)
    write(engine, "UPDATE variable SET value = :value WHERE id = '5'", value=stray)

    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,))

    assert (report.reencrypted, report.misses) == (12, 0)
    assert [(item.table, item.row_id, item.reason) for item in report.audit.failures] == [
        ("variable", "5", "unreadable_secret")
    ]
    assert report.audit.under_fallback == 0
    assert scalar(engine, "SELECT value FROM variable WHERE id = '5'") == stray
    assert "private-" not in repr(report)


@pytest.mark.parametrize("unreadable_first", [False, True], ids=["fallback-value-first", "unreadable-value-first"])
def test_reencrypt_moves_each_value_beside_an_unreadable_one(engine, keys, unreadable_first):
    """Each value is handled on its own: an unreadable value never stops its row's fallback values from moving."""
    old, new, stranger = keys
    token, other = encrypt_with_key("private-mcp", old), encrypt_with_key("private-other", stranger)
    env = {"OTHER": other, "TOKEN": token} if unreadable_first else {"TOKEN": token, "OTHER": other}
    write(engine, "UPDATE mcp_server SET config = :value", value=json.dumps({"env": env}))

    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,))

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
    original = online.encrypt_with_key

    def encrypt_while_the_app_writes(plaintext, key):
        if not raced:
            raced.append(plaintext)
            # An app process saves this row after the pass read it and before the pass writes it.
            write(engine, "UPDATE variable SET value = :value WHERE id = '0'", value=concurrent)
        return original(plaintext, key)

    monkeypatch.setattr(online, "encrypt_with_key", encrypt_while_the_app_writes)

    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,))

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

    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,))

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

    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,), max_passes=3)

    assert report.passes == 3
    assert report.reencrypted == 15
    assert report.audit.under_fallback == 1


@pytest.mark.parametrize("refused", [Participant, OfflineParticipant])
def test_reencrypt_refuses_participant_without_online_support(engine, keys, refused):
    old, new, _ = keys
    before = snapshot(engine)
    accepted, participant = OnlineParticipant(), refused()

    with pytest.raises(RotationError, match="online re-encryption"):
        reencrypt(engine=engine, active_key=new, fallback_keys=(old,), participants=[accepted, participant])

    assert snapshot(engine) == before
    assert accepted.calls == []
    assert participant.calls == []


def test_reencrypt_includes_online_participant_locations_without_offline_hooks(engine, keys):
    old, new, _ = keys
    write(engine, "CREATE TABLE enterprise_secret (id TEXT PRIMARY KEY, secret TEXT)")
    write(engine, "INSERT INTO enterprise_secret VALUES ('e', :value)", value=encrypt_with_key("private-e", old))
    participant = OnlineParticipant([SecretLocation("enterprise_secret", "id", "secret")])

    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,), participants=[participant])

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
        reencrypt(engine=engine, active_key=new, fallback_keys=(old,))

    assert snapshot(engine) == before


def test_reencrypt_skips_missing_tables(engine, keys):
    old, new, _ = keys
    write(engine, "DROP TABLE sso_config")

    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,))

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

    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,))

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
        reencrypt(engine=engine, active_key=new, fallback_keys=(old,))

    assert new not in str(exc.value)
    assert "private-0" not in str(exc.value)
    assert exc.value.__suppress_context__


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

    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,))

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

    again = reencrypt(engine=engine, active_key=new, fallback_keys=(old,))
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
    original = online.encrypt_with_key

    def encrypt_while_the_app_writes(plaintext, key):
        if plaintext == OVERRIDES and not raced:
            raced.append(plaintext)
            write(
                engine,
                "UPDATE job SET job_metadata = CAST(:value AS JSONB)",
                value=json.dumps(concurrent, ensure_ascii=False),
            )
        return original(plaintext, key)

    monkeypatch.setattr(online, "encrypt_with_key", encrypt_while_the_app_writes)

    report = reencrypt(engine=engine, active_key=new, fallback_keys=(old,))

    assert raced == [OVERRIDES]
    assert (report.reencrypted, report.misses) == (2, 1)
    assert report.audit.under_fallback == 0
    assert scalar(engine, "SELECT job_metadata FROM job") == concurrent
