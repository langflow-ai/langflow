"""A seeded SQLite database: 13 encrypted values across six secret locations, plus one legacy plaintext value."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from langflow.services.secrets.crypto import encrypt_sso_secret_with_key, encrypt_with_key
from sqlalchemy import create_engine, text

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from sqlalchemy.engine import Engine


def _seed(tmp_path: Path, key: str) -> Engine:
    engine = create_engine(f"sqlite:///{tmp_path / 'live.db'}")
    with engine.begin() as conn:
        for ddl in (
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
                {"id": str(index), "value": encrypt_with_key(f"private-{index}", key)},
            )
        conn.execute(
            text("INSERT INTO trigger_cleanup VALUES ('cleanup', :value)"),
            {"value": encrypt_with_key("private-cleanup", key)},
        )
        conn.execute(
            text("INSERT INTO connection_oauth VALUES ('oauth', :value)"),
            {"value": encrypt_with_key("private-verifier", key)},
        )
        conn.execute(
            text("INSERT INTO job VALUES ('job', :value)"),
            {
                "value": json.dumps(
                    {
                        "request_overrides_format": "fernet-json-v1",
                        "request_overrides": encrypt_with_key(
                            '{"version":1,"overrides":{"globals":{"secret":"x"}}}', key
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
                        "env": {"TOKEN": encrypt_with_key("private-mcp", key)},
                        "headers": {"Authorization": "legacy-plaintext"},
                    }
                )
            },
        )
    return engine


@pytest.fixture
def seeded_engine() -> Iterator[Callable[[Path, str], Engine]]:
    """Return ``seeded_engine(tmp_path, key)``.

    It writes ``live.db`` under ``tmp_path`` with every value under ``key``. Engines it builds are disposed
    after the test.
    """
    engines: list[Engine] = []

    def build(tmp_path: Path, key: str) -> Engine:
        engine = _seed(tmp_path, key)
        engines.append(engine)
        return engine

    yield build
    for engine in engines:
        engine.dispose()
