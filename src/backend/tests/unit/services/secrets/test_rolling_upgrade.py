"""A rolling upgrade to AES-256 and key separation, and the path back to a released version.

Each test follows a runbook in docs/features/zero-downtime-key-rotation.md, "Upgrade and key-separation
runbooks", and names its steps. A process is a settings object with its own configuration, and every process
in a test shares one database. ``ReleasedVersion`` stands in for a process on the last release: it uses the
secret key directly and reads any value without the Fernet prefix as plaintext.
"""

import json
import secrets
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import jwt
import pytest
from cryptography.fernet import Fernet, InvalidToken
from langflow.cli.secrets import secrets_app
from langflow.services.auth.keyring import secret_key_id, sign_jwt, validate, verify_jwt
from langflow.services.auth.service import AuthService
from langflow.services.secrets.crypto import legacy_short_key
from langflow.services.secrets.formats import AES_256_GCM, FERNET, SSO_AES_256_GCM, V2_PREFIX, v2_key_id, value_format
from langflow.services.secrets.rotation import audit
from langflow.services.task import maintenance
from lfx.services.settings.auth import AuthSettings, JWTAlgorithm
from lfx.services.settings.constants import MINIMUM_SECRET_KEY_LENGTH
from pydantic import SecretStr
from sqlalchemy import text
from typer.testing import CliRunner

from .conftest import ReleasedVersion

_TASK_ID = "task-id"
_TASK_NAME = "task.name"
# The seeded job's request overrides, as conftest writes them.
_OVERRIDES = '{"version":1,"overrides":{"globals":{"secret":"x"}}}'
# The secret key shapes a deployment runs with: a generated Fernet key; Langflow's own generated key,
# secrets.token_urlsafe(32), which is 43 characters and needs base64 padding; and a hand-typed key shorter than
# 32 characters, which both versions derive a Fernet key from with SHA-256.
_KEY_SHAPES = [
    pytest.param(lambda: Fernet.generate_key().decode(), id="fernet-key"),
    pytest.param(lambda: secrets.token_urlsafe(32), id="generated-key"),
    pytest.param(
        lambda: "short-root-key",
        id="short-key",
        # PyJWT warns that the HMAC key is short. Both versions sign with it as it is, and startup warns about it.
        marks=pytest.mark.filterwarnings("ignore::jwt.warnings.InsecureKeyLengthWarning"),
    ),
]


class NewVersion:
    """A process on the version with AES-256 and key separation, using the product code as the app does.

    It has the same methods as ``ReleasedVersion``, so either can stand on each side of a rollout.
    """

    def __init__(
        self,
        tmp_path,
        name: str,
        active: str,
        fallbacks: str = "",
        *,
        key_mode: str = "derived",
        signing_key: str = "",
        signing_fallbacks: str = "",
    ) -> None:
        directory = tmp_path / name
        directory.mkdir()
        # Every key setting is pinned, so no exported LANGFLOW_ variable changes what a process signs or writes.
        settings = AuthSettings(CONFIG_DIR=str(directory), ALGORITHM=JWTAlgorithm.HS256)
        settings.SECRET_KEY = SecretStr(active)
        settings.SECRET_KEY_FALLBACKS = SecretStr(fallbacks)
        settings.SECRET_KEY_MODE = key_mode
        settings.TOKEN_SIGNING_KEY = SecretStr(signing_key)
        settings.TOKEN_SIGNING_KEY_FALLBACKS = SecretStr(signing_fallbacks)
        self.key_mode = key_mode
        self.settings = SimpleNamespace(auth_settings=settings)

    def encrypt(self, plaintext: str) -> str:
        return AuthService(self.settings).encrypt_api_key(plaintext)

    def decrypt_api_key(self, stored: str) -> str:
        return AuthService(self.settings).decrypt_api_key(stored)

    def sign(self, payload: dict) -> str:
        return sign_jwt(self.settings, payload)

    def verify(self, token: str) -> dict:
        return verify_jwt(self.settings, token)

    def task_headers(self, caller: UUID, task_id: str, task_name: str) -> dict:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(maintenance, "admitted_maintenance_caller", lambda: caller)
            patch.setattr(maintenance, "get_settings_service", lambda: self.settings)
            return maintenance.maintenance_task_headers(task_id, task_name)

    def verified_task_caller(self, headers: object, task_id: str, task_name: str) -> UUID | None:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(maintenance, "get_settings_service", lambda: self.settings)
            return maintenance.verified_task_caller(headers, task_id, task_name)


@pytest.fixture(autouse=True)
def _no_participants(monkeypatch):
    monkeypatch.setattr("langflow.cli.secrets.load_participants", lambda: ())


def _claims(minutes: int = 5) -> dict:
    return {"sub": "user", "exp": datetime.now(timezone.utc) + timedelta(minutes=minutes)}


def _store(engine, process) -> str:
    """Store one credential as ``process`` writes it, and return its row ID. Its plaintext is ``private-<row ID>``."""
    row_id = uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            text("INSERT INTO variable VALUES (:id, 'Credential', :value)"),
            {"id": row_id, "value": process.encrypt(f"private-{row_id}")},
        )
    return row_id


def _store_pre_1_10_1(engine, key: str) -> None:
    """Store one credential as a release before 1.10.1 wrote it under a short key, with that key's older derivation."""
    fernet = Fernet(legacy_short_key(key))
    _store(engine, SimpleNamespace(encrypt=lambda plaintext: fernet.encrypt(plaintext.encode()).decode()))


def _load(engine, row_id: str) -> str:
    with engine.connect() as conn:
        return conn.execute(text("SELECT value FROM variable WHERE id = :id"), {"id": row_id}).scalar_one()


def _write_format(process) -> str:
    """Return the format a process writes: Fernet on a released version or in legacy mode, lf:v2: in derived mode."""
    if isinstance(process, ReleasedVersion) or process.key_mode == "legacy":
        return FERNET
    return AES_256_GCM


def _stored_credentials(engine) -> list[tuple[str, str]]:
    """Return (plaintext, stored value) for every stored credential.

    The SSO client secret is left out: its envelope is the same in every version, and no format change touches it.
    """
    with engine.connect() as conn:
        pairs = [(f"private-{row_id}", value) for row_id, value in conn.execute(text("SELECT id, value FROM variable"))]
        pairs.append(
            ("private-cleanup", conn.execute(text("SELECT encrypted_credential FROM trigger_cleanup")).scalar_one())
        )
        pairs.append(
            ("private-verifier", conn.execute(text("SELECT encrypted_verifier FROM connection_oauth")).scalar_one())
        )
        job = json.loads(conn.execute(text("SELECT job_metadata FROM job")).scalar_one())
        config = json.loads(conn.execute(text("SELECT config FROM mcp_server")).scalar_one())
    pairs.append((_OVERRIDES, job["request_overrides"]))
    pairs.append(("private-mcp", config["env"]["TOKEN"]))
    return pairs


def _reads_everything(process, engine) -> None:
    for plaintext, stored in _stored_credentials(engine):
        assert process.decrypt_api_key(stored) == plaintext


def _interoperate(engine, left, right) -> None:
    """Two processes in one rollout read, verify, and accept everything the other makes.

    Each stores a value in the format its version and mode write, then each reads every stored value, the other's
    included, verifies a token the other signs, and accepts a maintenance task the other signs.
    """
    for writer in (left, right):
        row_id = _store(engine, writer)
        stored = _load(engine, row_id)
        # A writer that stopped encrypting would still read back unchanged, so check what it stored.
        assert stored != f"private-{row_id}"
        assert value_format(stored) == _write_format(writer)
    for writer, reader in ((left, right), (right, left)):
        _reads_everything(reader, engine)
        assert reader.verify(writer.sign(_claims()))["sub"] == "user"
        caller = uuid4()
        headers = writer.task_headers(caller, _TASK_ID, _TASK_NAME)
        assert reader.verified_task_caller(headers, _TASK_ID, _TASK_NAME) == caller


def _audit_report(engine, key: str, *fallbacks: str):
    with engine.connect() as conn:
        return audit(conn, key, fallbacks=fallbacks)


def _secrets(monkeypatch, engine, key: str, command: str, *args: str, fallbacks: tuple[str, ...] = ()):
    """Run ``langflow secrets <command>`` on the shared database, with the keys every process runs with."""
    monkeypatch.setenv("TEST_UPGRADE_KEY", key)
    monkeypatch.setenv("TEST_UPGRADE_DATABASE", engine.url.render_as_string(hide_password=False))
    if fallbacks:
        monkeypatch.setenv("TEST_UPGRADE_FALLBACKS", ",".join(fallbacks))
    else:
        monkeypatch.delenv("TEST_UPGRADE_FALLBACKS", raising=False)
    return CliRunner().invoke(
        secrets_app,
        [
            command,
            "--key-env",
            "TEST_UPGRADE_KEY",
            "--database-url-env",
            "TEST_UPGRADE_DATABASE",
            "--fallback-keys-env",
            "TEST_UPGRADE_FALLBACKS",
            *args,
        ],
    )


def _reencrypt(monkeypatch, engine, key: str, encryption_format: str, *, fallbacks: tuple[str, ...] = ()):
    """Run the runbooks' ``reencrypt``: ``--no-fallback-keys`` with no rotation in progress, else each fallback's ID."""
    expected = [arg for fallback in fallbacks for arg in ("--expect-fallback-key-id", secret_key_id(fallback))]
    return _secrets(
        monkeypatch,
        engine,
        key,
        "reencrypt",
        "--expect-active-key-id",
        secret_key_id(key),
        *(expected or ["--no-fallback-keys"]),
        "--encryption-format",
        encryption_format,
        fallbacks=fallbacks,
    )


def _require_format(monkeypatch, engine, key: str, encryption_format: str):
    """Run the runbooks' ``audit --require-format``. Its exit code is the gate."""
    return _secrets(monkeypatch, engine, key, "audit", "--require-format", encryption_format)


@pytest.mark.parametrize("make_key", _KEY_SHAPES)
def test_hold_step_released_and_legacy_processes_read_and_verify_each_other(tmp_path, seeded_engine, make_key):
    """Rolling upgrade, steps 1 and 2: under the hold, released and upgraded processes run side by side."""
    key = make_key()
    # Before the upgrade, every stored value is a Fernet token a released version wrote.
    engine = seeded_engine(tmp_path, key, FERNET)
    if len(key) < MINIMUM_SECRET_KEY_LENGTH:
        # A deployment on a short key can still hold a value written before 1.10.1, under the older derivation.
        _store_pre_1_10_1(engine, key)
    released = ReleasedVersion(key)
    _reads_everything(released, engine)

    # 1. Hold: every process gets LANGFLOW_SECRET_KEY_MODE=legacy. A released version ignores it.
    # 2. Upgrade: during the rollout, a process not yet upgraded runs beside an upgraded one in legacy mode.
    upgraded = NewVersion(tmp_path, "upgraded", key, key_mode="legacy")
    _interoperate(engine, released, upgraded)


def test_release_step_legacy_and_derived_processes_read_and_verify_each_other(tmp_path, seeded_engine):
    """Rolling upgrade, step 3: processes in legacy and derived mode run side by side."""
    key = Fernet.generate_key().decode()
    engine = seeded_engine(tmp_path, key, FERNET)
    legacy = NewVersion(tmp_path, "legacy", key, key_mode="legacy")
    _store(engine, legacy)  # written under the hold

    # 3. Release: every process runs the new version, the setting is removed, and processes roll to derived mode.
    derived = NewVersion(tmp_path, "derived", key)
    _interoperate(engine, legacy, derived)

    # The database now holds both formats, and each mode has read all of it.
    assert set(_audit_report(engine, key).by_format) == {FERNET, AES_256_GCM, SSO_AES_256_GCM}


def test_convert_then_prove(tmp_path, seeded_engine, monkeypatch):
    """Rolling upgrade, steps 4 and 5: convert every stored credential to AES-256, then prove none is left in Fernet."""
    key = Fernet.generate_key().decode()
    engine = seeded_engine(tmp_path, key, FERNET)
    _store(engine, NewVersion(tmp_path, "legacy", key, key_mode="legacy"))  # written under the hold
    derived = NewVersion(tmp_path, "derived", key)
    _store(engine, derived)  # written after the release step

    # The prove step's gate fails before the convert step: 12 seeded credentials and one written under the hold.
    unproven = _require_format(monkeypatch, engine, key, AES_256_GCM)
    assert unproven.exit_code == 1, unproven.output
    assert json.loads(unproven.output)["by_format"] == {FERNET: 13, AES_256_GCM: 1, SSO_AES_256_GCM: 1}

    # 4. Convert.
    converted = _reencrypt(monkeypatch, engine, key, AES_256_GCM)
    assert converted.exit_code == 0, converted.output
    report = json.loads(converted.output)["reencrypt"]
    assert report["encryption_format"] == AES_256_GCM
    assert report["reencrypted"] == 13

    # 5. Prove.
    proven = _require_format(monkeypatch, engine, key, AES_256_GCM)
    assert proven.exit_code == 0, proven.output
    proof = json.loads(proven.output)
    assert proof["by_format"] == {AES_256_GCM: 14, SSO_AES_256_GCM: 1}
    assert proof["failures"] == []

    # Every credential is an lf:v2: value under the key, and a derived process reads them all.
    for _, stored in _stored_credentials(engine):
        assert v2_key_id(stored) == secret_key_id(key)
    _reads_everything(derived, engine)


def test_tokens_from_before_the_release_step_still_verify_after_it(tmp_path):
    """Rolling upgrade: tokens signed before step 3 keep verifying until they expire, so nobody signs in again."""
    key = Fernet.generate_key().decode()
    released = ReleasedVersion(key)
    legacy = NewVersion(tmp_path, "legacy", key, key_mode="legacy")
    # Sessions and queued maintenance tasks signed before the upgrade, and during it under the hold.
    caller = uuid4()
    earlier = [
        (signer.sign(_claims()), signer.task_headers(caller, _TASK_ID, _TASK_NAME)) for signer in (released, legacy)
    ]
    expired = released.sign(_claims(minutes=-1))

    # 3. Release: from here on, processes sign with the derived key and a kid.
    derived = NewVersion(tmp_path, "derived", key)
    assert jwt.get_unverified_header(derived.sign(_claims()))["kid"] == secret_key_id(key)
    for token, headers in earlier:
        assert "kid" not in jwt.get_unverified_header(token)
        assert derived.verify(token)["sub"] == "user"
        assert derived.verified_task_caller(headers, _TASK_ID, _TASK_NAME) == caller
    # Once a token from before expires, it reports expiry, not a bad signature.
    with pytest.raises(jwt.ExpiredSignatureError):
        derived.verify(expired)


@pytest.mark.parametrize("make_key", _KEY_SHAPES)
def test_skipping_the_hold_step_is_unsafe(tmp_path, seeded_engine, make_key):
    """Rolling upgrade without step 1: a released process runs beside a derived one.

    This test asserts the unsafe outcome on purpose. It shows why the hold step exists, and fails if a derived
    process ever writes or signs something a released version could read.
    """
    key = make_key()
    engine = seeded_engine(tmp_path, key, FERNET)
    released = ReleasedVersion(key)
    # 2. Upgrade with no hold: the upgraded process runs in derived mode, the default.
    derived = NewVersion(tmp_path, "derived", key)

    stored = _load(engine, _store(engine, derived))
    # The released process reads the AES-256 value as plaintext, so it would send the ciphertext as the credential.
    assert stored.startswith(V2_PREFIX)
    assert released.decrypt_api_key(stored) == stored
    # It rejects every token and maintenance task the derived process signs.
    with pytest.raises(jwt.InvalidSignatureError):
        released.verify(derived.sign(_claims()))
    headers = derived.task_headers(uuid4(), _TASK_ID, _TASK_NAME)
    assert released.verified_task_caller(headers, _TASK_ID, _TASK_NAME) is None

    # The failure runs one way only: the derived process reads and verifies everything the released one makes.
    _store(engine, released)
    _reads_everything(derived, engine)
    assert derived.verify(released.sign(_claims()))["sub"] == "user"


@pytest.mark.parametrize("make_key", _KEY_SHAPES)
def test_downgrade_path(tmp_path, seeded_engine, monkeypatch, make_key):
    """Before a downgrade, steps 1 to 6: return every value to Fernet, prove it, and start the released version."""
    key = make_key()
    # An upgraded and converted deployment: every stored credential is an lf:v2: value.
    engine = seeded_engine(tmp_path, key)
    derived = NewVersion(tmp_path, "derived", key)
    unrefreshed = derived.sign(_claims())

    # 1. No token-signing key is set, so there is none to remove.
    # 2. Set LANGFLOW_SECRET_KEY_MODE=legacy and roll: derived and legacy processes run side by side.
    legacy = NewVersion(tmp_path, "legacy", key, key_mode="legacy")
    _interoperate(engine, derived, legacy)
    session = legacy.sign(_claims())
    caller = uuid4()
    task = legacy.task_headers(caller, _TASK_ID, _TASK_NAME)
    unconverted = _require_format(monkeypatch, engine, key, FERNET)
    assert unconverted.exit_code == 1, unconverted.output

    # 3. Convert back to Fernet.
    converted = _reencrypt(monkeypatch, engine, key, FERNET)
    assert converted.exit_code == 0, converted.output
    assert json.loads(converted.output)["reencrypt"]["encryption_format"] == FERNET

    # 4. The audit passes.
    first = _require_format(monkeypatch, engine, key, FERNET)
    assert first.exit_code == 0, first.output

    # 5. Stop every process and run the same audit once more. No request wrote a value back, so it still passes.
    final = _require_format(monkeypatch, engine, key, FERNET)
    assert final.exit_code == 0, final.output
    # 12 seeded credentials, plus one each from the derived and the legacy process.
    assert json.loads(final.output)["by_format"] == {FERNET: 14, SSO_AES_256_GCM: 1}

    # 6. Start the released version. It reads every stored value and accepts what the legacy processes signed.
    released = ReleasedVersion(key)
    _reads_everything(released, engine)
    assert released.verify(session)["sub"] == "user"
    assert released.verified_task_caller(task, _TASK_ID, _TASK_NAME) == caller
    # A session that has not refreshed since step 2 signs in again.
    with pytest.raises(jwt.InvalidSignatureError):
        released.verify(unrefreshed)


def test_downgrade_step_1_runs_the_token_signing_runbook_in_reverse(tmp_path, seeded_engine):
    """Before a downgrade, step 1 with a token-signing key set: "Giving HS256 token signing its own key" in reverse.

    Each step is a rollout, so the processes on either side of it read, verify, and accept what the other makes.
    """
    key, signing_key = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    engine = seeded_engine(tmp_path, key)
    # Where that runbook ends: the token-signing key signs, and the secret key verifies no token.
    retired = NewVersion(tmp_path, "retired", key, signing_key=signing_key)
    # 1.1 Keep the token-signing key, and list the secret key as a token-signing fallback.
    switched = NewVersion(tmp_path, "switched", key, signing_key=signing_key, signing_fallbacks=key)
    # 1.2 Remove the token-signing key, and list it as a token-signing fallback. The secret key signs again.
    staged = NewVersion(tmp_path, "staged", key, signing_fallbacks=signing_key)
    # 1.3 After the longer of the token lifetimes, remove the fallback: no token-signing key is left.
    unset = NewVersion(tmp_path, "unset", key)
    issued = retired.sign(_claims())
    assert jwt.get_unverified_header(issued)["kid"] == secret_key_id(signing_key)

    for process in (retired, switched, staged, unset):
        validate(process.settings)
    for left, right in ((retired, switched), (switched, staged), (staged, unset)):
        _interoperate(engine, left, right)
    assert jwt.get_unverified_header(staged.sign(_claims()))["kid"] == secret_key_id(key)
    # Inside the wait, a token the token-signing key signed still verifies. Once that key is gone, none does.
    assert staged.verify(issued)["sub"] == "user"
    with pytest.raises(jwt.InvalidSignatureError):
        unset.verify(issued)

    # 2. Hold: with no token-signing key left, legacy mode starts, and the earlier version verifies what it signs.
    legacy = NewVersion(tmp_path, "legacy", key, key_mode="legacy")
    validate(legacy.settings)
    _interoperate(engine, unset, legacy)
    released = ReleasedVersion(key)
    assert released.verify(legacy.sign(_claims()))["sub"] == "user"


def test_downgrade_audit_catches_a_late_write_back(tmp_path, seeded_engine, monkeypatch):
    """Before a downgrade, step 5: a request that read a value before step 3 writes it back after step 4.

    This test asserts the unsafe outcome on purpose. The audit in step 4 passes, the late write-back restores an
    lf:v2: field, and only the audit with every process stopped catches it.
    """
    key = Fernet.generate_key().decode()
    engine = seeded_engine(tmp_path, key)
    # 2. Every process runs in legacy mode. A request reads an MCP server's config, its token an lf:v2: value.
    with engine.connect() as conn:
        as_read = json.loads(conn.execute(text("SELECT config FROM mcp_server")).scalar_one())
    restored = as_read["env"]["TOKEN"]
    assert value_format(restored) == AES_256_GCM

    # 3. and 4. Convert back to Fernet, and the audit passes.
    assert _reencrypt(monkeypatch, engine, key, FERNET).exit_code == 0
    first = _require_format(monkeypatch, engine, key, FERNET)
    assert first.exit_code == 0, first.output

    # The request changes another field and writes the whole config back, with the token as it read it.
    as_read["command"] = "uvx"
    with engine.begin() as conn:
        conn.execute(text("UPDATE mcp_server SET config = :config WHERE id = 'mcp'"), {"config": json.dumps(as_read)})

    # 5. With every process stopped, the same audit fails and counts the lf:v2: value.
    second = _require_format(monkeypatch, engine, key, FERNET)
    assert second.exit_code == 1, second.output
    assert json.loads(second.output)["by_format"] == {FERNET: 11, AES_256_GCM: 1, SSO_AES_256_GCM: 1}
    # Started now, the released version would send the ciphertext to the MCP server as its token.
    released = ReleasedVersion(key)
    assert released.decrypt_api_key(restored) == restored

    # The audit failed, so start the processes, repeat steps 3 and 4, and stop them again.
    repeated = _reencrypt(monkeypatch, engine, key, FERNET)
    assert repeated.exit_code == 0, repeated.output
    assert json.loads(repeated.output)["reencrypt"]["reencrypted"] == 1
    again = _require_format(monkeypatch, engine, key, FERNET)
    assert again.exit_code == 0, again.output

    # 6. Start the released version.
    _reads_everything(released, engine)


def test_rotation_in_derived_mode(tmp_path, seeded_engine, monkeypatch):
    """The scheduled rotation of LANGFLOW_SECRET_KEY, its four steps as in test_rolling_rotation, with lf:v2: values."""
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    c0 = NewVersion(tmp_path, "c0", old)
    c1 = NewVersion(tmp_path, "c1", old, new)
    c2 = NewVersion(tmp_path, "c2", new, old)
    c3 = NewVersion(tmp_path, "c3", new)
    # Every stored credential is an lf:v2: value under the old key.
    engine = seeded_engine(tmp_path, old)

    # 1. Stage and 2. Switch: during each rollout, neighbors read, verify, and accept what the other makes.
    _interoperate(engine, c0, c1)
    _interoperate(engine, c1, c2)
    before = _audit_report(engine, new, old)
    # 12 seeded credentials, the SSO client secret, and the three values C0 and C1 wrote. C2 wrote one under new.
    assert before.by_key == {secret_key_id(old): 16, secret_key_id(new): 1}

    # 3. Re-encrypt with the switch configuration's keys.
    moved = _reencrypt(monkeypatch, engine, new, AES_256_GCM, fallbacks=(old,))
    assert moved.exit_code == 0, moved.output
    assert json.loads(moved.output)["reencrypt"]["reencrypted"] == before.under_fallback
    for _, stored in _stored_credentials(engine):
        assert v2_key_id(stored) == secret_key_id(new)

    # 4. Retire: the gate passes right before the old key is removed.
    gate = _secrets(
        monkeypatch,
        engine,
        new,
        "audit",
        "--require-active",
        "--expect-active-key-id",
        secret_key_id(new),
        "--expect-fallback-key-id",
        secret_key_id(old),
        fallbacks=(old,),
    )
    assert gate.exit_code == 0, gate.output
    # During the rollout, C3 holds only the new key. It reads every stored value and verifies what C2 signs.
    _interoperate(engine, c2, c3)
    # After the rollout, the plain audit finds no value written back late under the old key.
    after = _secrets(monkeypatch, engine, new, "audit")
    assert after.exit_code == 0, after.output

    # C3 rejects a value, a token, and a task only the retired key made.
    with pytest.raises(InvalidToken):
        c3.decrypt_api_key(c0.encrypt("private-retired"))
    with pytest.raises(jwt.InvalidSignatureError):
        c3.verify(c0.sign(_claims()))
    headers = c0.task_headers(uuid4(), _TASK_ID, _TASK_NAME)
    assert c3.verified_task_caller(headers, _TASK_ID, _TASK_NAME) is None
