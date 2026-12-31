"""Shared fixtures for the secrets tests.

``seeded_engine`` builds a SQLite database holding 13 encrypted values across six secret locations, plus one
legacy plaintext value. ``ReleasedVersion`` stands in for a process on the last release before AES-256 and key
separation.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import random
from typing import TYPE_CHECKING, Any
from uuid import UUID

import jwt
import pytest
from cryptography.fernet import Fernet, MultiFernet
from langflow.services.secrets.crypto import encrypt_sso_secret_with_key, encrypt_with_key
from langflow.services.secrets.formats import AES_256_GCM
from sqlalchemy import create_engine, text

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from sqlalchemy.engine import Engine


def _seed(tmp_path: Path, key: str, encryption_format: str) -> Engine:
    engine = create_engine(f"sqlite:///{tmp_path / 'live.db'}")
    with engine.begin() as conn:
        for ddl in (
            'CREATE TABLE "user" (id TEXT PRIMARY KEY, store_api_key TEXT)',
            "CREATE TABLE variable (id TEXT PRIMARY KEY, type TEXT, value TEXT)",
            "CREATE TABLE trigger_cleanup (id TEXT PRIMARY KEY, encrypted_credential TEXT)",
            "CREATE TABLE connection_oauth (connection_id TEXT PRIMARY KEY, encrypted_verifier TEXT)",
            "CREATE TABLE job (job_id TEXT PRIMARY KEY, job_metadata JSON)",
            "CREATE TABLE sso_config (id TEXT PRIMARY KEY, client_secret_encrypted TEXT)",
            "CREATE TABLE mcp_server (id TEXT PRIMARY KEY, config JSON)",
            "CREATE TABLE secret_rotation (id TEXT PRIMARY KEY, instance_uid TEXT, "
            "old_fingerprint TEXT, new_fingerprint TEXT, "
            "backup_sha256 TEXT, rotated_values INTEGER, completed_at DATETIME)",
        ):
            conn.execute(text(ddl))
        for index in range(8):
            conn.execute(
                text("INSERT INTO variable VALUES (:id, 'Credential', :value)"),
                {"id": str(index), "value": encrypt_with_key(f"private-{index}", key, encryption_format)},
            )
        conn.execute(
            text("INSERT INTO trigger_cleanup VALUES ('cleanup', :value)"),
            {"value": encrypt_with_key("private-cleanup", key, encryption_format)},
        )
        conn.execute(
            text("INSERT INTO connection_oauth VALUES ('oauth', :value)"),
            {"value": encrypt_with_key("private-verifier", key, encryption_format)},
        )
        conn.execute(
            text("INSERT INTO job VALUES ('job', :value)"),
            {
                "value": json.dumps(
                    {
                        "request_overrides_format": "fernet-json-v1",
                        "request_overrides": encrypt_with_key(
                            '{"version":1,"overrides":{"globals":{"secret":"x"}}}', key, encryption_format
                        ),
                        "preserve": 1,
                    }
                )
            },
        )
        conn.execute(
            text("INSERT INTO sso_config VALUES ('sso', :value)"),
            {"value": encrypt_sso_secret_with_key("private-sso", key)},
        )
        conn.execute(
            text("INSERT INTO mcp_server VALUES ('mcp', :value)"),
            {
                "value": json.dumps(
                    {
                        "env": {"TOKEN": encrypt_with_key("private-mcp", key, encryption_format)},
                        "headers": {"Authorization": "legacy-plaintext"},
                    }
                )
            },
        )
    return engine


@pytest.fixture
def seeded_engine() -> Iterator[Callable[..., Engine]]:
    """Return ``seeded_engine(tmp_path, key, encryption_format=AES_256_GCM)``.

    It writes ``live.db`` under ``tmp_path`` with every value under ``key``, each credential in
    ``encryption_format``. The SSO client secret keeps its own envelope. Engines it builds are disposed
    after the test.
    """
    engines: list[Engine] = []

    def build(tmp_path: Path, key: str, encryption_format: str = AES_256_GCM) -> Engine:
        engine = _seed(tmp_path, key, encryption_format)
        engines.append(engine)
        return engine

    yield build
    for engine in engines:
        engine.dispose()


_RELEASED_MINIMUM_SECRET_KEY_LENGTH = 32


def _released_fernet_key(secret_key: str) -> bytes:
    """1.14's ``ensure_fernet_key``: the SHA-256 of a short key, otherwise the key with base64 padding added."""
    if len(secret_key) < _RELEASED_MINIMUM_SECRET_KEY_LENGTH:
        return base64.urlsafe_b64encode(hashlib.sha256(secret_key.encode()).digest())
    remainder = len(secret_key) % 4
    return (secret_key if remainder == 0 else secret_key + "=" * (4 - remainder)).encode()


def _released_pre_1_10_1_fernet_key(secret_key: str) -> bytes:
    """1.14's ``_ensure_legacy_fernet_key``: a short key's Fernet key before 1.10.1, used only to read."""
    legacy_random = random.Random(secret_key)  # noqa: S311 - reproduces a historical derivation, never encrypts
    return base64.urlsafe_b64encode(bytes(legacy_random.getrandbits(8) for _ in range(32)))


class ReleasedVersion:
    """A process on Langflow 1.14, which uses the secret key directly for every operation.

    It is built from ``cryptography`` and ``jwt`` alone, as that release is, so it knows nothing of ``lf:v2:``
    values, derived keys, or a ``kid`` header. Its Fernet keys come from the secret key as that release derives
    them, so it takes any secret key that release takes.
    """

    _MAINTENANCE_HEADER = "langflow_maintenance_caller"

    def __init__(self, secret_key: str) -> None:
        self._secret_key = secret_key
        # As 1.14's get_fernet and get_fernet_for_decryption: a short key also reads values written before 1.10.1.
        self._fernet = Fernet(_released_fernet_key(secret_key))
        self._decryption_fernet: Fernet | MultiFernet = self._fernet
        if len(secret_key) < _RELEASED_MINIMUM_SECRET_KEY_LENGTH:
            self._decryption_fernet = MultiFernet([self._fernet, Fernet(_released_pre_1_10_1_fernet_key(secret_key))])

    def encrypt(self, plaintext: str) -> str:
        """Write a stored value as a Fernet token under the secret key."""
        return self._fernet.encrypt(plaintext.encode()).decode()

    def decrypt_api_key(self, stored: str) -> str:
        """Read a stored value: anything not starting with ``gAAAAA`` is plaintext, and a failure reads as ``""``."""
        if not isinstance(stored, str) or not stored:
            return ""
        if not stored.startswith("gAAAAA"):
            return stored
        # As 1.14 does: after any failure, retry with the raw string, and read a second failure as an empty value.
        try:
            return self._decryption_fernet.decrypt(stored.encode()).decode()
        except Exception:
            try:
                return self._decryption_fernet.decrypt(stored).decode()
            except Exception:
                return ""

    def sign(self, payload: dict[str, Any]) -> str:
        """Sign an HS256 token with the secret key itself, with no ``kid``."""
        return jwt.encode(payload, self._secret_key, "HS256")

    def verify(self, token: str) -> dict[str, Any]:
        """Verify an HS256 token with the secret key itself, whatever its header says."""
        return jwt.decode(token, self._secret_key, algorithms=["HS256"])

    def _maintenance_signature(self, caller: str, task_id: str, task_name: str) -> str:
        payload = json.dumps(["maintenance-v1", caller, task_id, task_name], separators=(",", ":"))
        return hmac.new(self._secret_key.encode(), payload.encode(), hashlib.sha256).hexdigest()

    def task_headers(self, caller: UUID, task_id: str, task_name: str) -> dict[str, dict[str, str]]:
        """Sign a maintenance task's caller with the secret key itself."""
        value = str(caller)
        return {
            self._MAINTENANCE_HEADER: {
                "caller": value,
                "signature": self._maintenance_signature(value, task_id, task_name),
            }
        }

    def verified_task_caller(self, headers: object, task_id: str, task_name: str) -> UUID | None:
        """Accept a maintenance task's caller only when the secret key itself signed it."""
        if not isinstance(headers, dict) or not isinstance(envelope := headers.get(self._MAINTENANCE_HEADER), dict):
            return None
        caller, signature = envelope.get("caller"), envelope.get("signature")
        if not isinstance(caller, str) or not isinstance(signature, str):
            return None
        if not hmac.compare_digest(signature, self._maintenance_signature(caller, task_id, task_name)):
            return None
        try:
            return UUID(caller)
        except ValueError:
            return None
