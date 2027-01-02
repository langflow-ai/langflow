"""Structure tests for the per-user variable lookup index.

Startup imports environment variables with one ``WHERE user_id = ? AND name = ?`` lookup per user and name,
and flows resolve global variables the same way. Without an index each lookup reads the whole table.

Runs on sqlite and (when configured) postgres.
"""

from __future__ import annotations

import secrets
import uuid
from datetime import datetime, timezone

from alembic import command
from sqlalchemy import create_engine, inspect, text

from .test_migration_execution import _engine_url, _make_alembic_cfg, db_url  # noqa: F401

_PREVIOUS_REVISION = "5cddf0859de4"  # pragma: allowlist secret
_INDEX = "ix_variable_user_id"
_COLUMNS = ["user_id"]


def _variable_indexes(connection) -> dict[str, list[str]]:
    return {index["name"]: list(index["column_names"]) for index in inspect(connection).get_indexes("variable")}


def _uuid(connection, value: uuid.UUID) -> str:
    return value.hex if connection.dialect.name == "sqlite" else str(value)


def _insert_variable(connection, name: str = "OPENAI_API_KEY") -> tuple[str, str]:
    user_id = uuid.uuid4()
    now = datetime(2026, 1, 1, tzinfo=timezone.utc).replace(tzinfo=None)
    connection.execute(
        text(
            'INSERT INTO "user" (id, username, password, is_active, is_superuser, create_at, updated_at)'
            " VALUES (:id, :username, 'x', :active, :superuser, :now, :now)"
        ),
        {
            "id": _uuid(connection, user_id),
            "username": f"u-{user_id.hex[:8]}",
            "active": True,
            "superuser": False,
            "now": now,
        },
    )
    variable_id = uuid.uuid4()
    connection.execute(
        text(
            "INSERT INTO variable (id, name, value, type, user_id, created_at, updated_at)"
            " VALUES (:id, :name, 'encrypted', 'Credential', :user_id, :now, :now)"
        ),
        {"id": _uuid(connection, variable_id), "name": name, "user_id": _uuid(connection, user_id), "now": now},
    )
    return _uuid(connection, user_id), _uuid(connection, variable_id)


def _lookup_plan(connection, user_id: str) -> str:
    query = "SELECT * FROM variable WHERE user_id = :user_id AND name = 'OPENAI_API_KEY'"
    if connection.dialect.name == "sqlite":
        rows = connection.execute(text(f"EXPLAIN QUERY PLAN {query}"), {"user_id": user_id}).all()
        return " ".join(str(row[-1]) for row in rows)
    # A test table is tiny, so PostgreSQL would scan it anyway; ask whether the index can serve the lookup.
    connection.execute(text("SET LOCAL enable_seqscan = off"))
    return " ".join(row[0] for row in connection.execute(text(f"EXPLAIN {query}"), {"user_id": user_id}).all())


def test_variable_lookup_index_exists_at_head(db_url):  # noqa: F811
    command.upgrade(_make_alembic_cfg(db_url), "head")

    engine = create_engine(_engine_url(db_url))
    try:
        with engine.connect() as connection:
            assert _variable_indexes(connection).get(_INDEX) == _COLUMNS
    finally:
        engine.dispose()


def test_variable_lookup_by_user_and_name_uses_the_index(db_url):  # noqa: F811
    command.upgrade(_make_alembic_cfg(db_url), "head")

    engine = create_engine(_engine_url(db_url))
    try:
        with engine.begin() as connection:
            user_id, _ = _insert_variable(connection)
            plan = _lookup_plan(connection, user_id)
        assert _INDEX in plan, plan
    finally:
        engine.dispose()


def test_variable_lookup_index_upgrade_is_idempotent(db_url):  # noqa: F811
    alembic_cfg = _make_alembic_cfg(db_url)
    command.upgrade(alembic_cfg, "head")
    # Rewind only the version stamp so the upgrade runs again over the existing index.
    command.stamp(alembic_cfg, _PREVIOUS_REVISION)
    command.upgrade(alembic_cfg, "head")

    engine = create_engine(_engine_url(db_url))
    try:
        with engine.connect() as connection:
            assert _variable_indexes(connection).get(_INDEX) == _COLUMNS
    finally:
        engine.dispose()


def test_variable_lookup_index_downgrade_drops_only_the_index(db_url):  # noqa: F811
    alembic_cfg = _make_alembic_cfg(db_url)
    command.upgrade(alembic_cfg, _PREVIOUS_REVISION)
    engine = create_engine(_engine_url(db_url))
    try:
        with engine.connect() as connection:
            before = _variable_indexes(connection)
        command.upgrade(alembic_cfg, "head")
        with engine.begin() as connection:
            _, variable_id = _insert_variable(connection)

        command.downgrade(alembic_cfg, _PREVIOUS_REVISION)

        with engine.connect() as connection:
            assert _variable_indexes(connection) == before
            kept = connection.execute(
                text("SELECT count(*) FROM variable WHERE id = :id"), {"id": variable_id}
            ).scalar()
            assert kept == 1
    finally:
        engine.dispose()


def test_variable_lookup_index_upgrade_keeps_a_long_existing_name(db_url):  # noqa: F811
    # The name column has no length limit, and PostgreSQL rejects a B-tree entry above about 2,700 bytes.
    long_name = secrets.token_urlsafe(6000)
    alembic_cfg = _make_alembic_cfg(db_url)
    command.upgrade(alembic_cfg, _PREVIOUS_REVISION)
    engine = create_engine(_engine_url(db_url))
    try:
        with engine.begin() as connection:
            _, variable_id = _insert_variable(connection, name=long_name)

        command.upgrade(alembic_cfg, "head")

        with engine.connect() as connection:
            assert _variable_indexes(connection).get(_INDEX) == _COLUMNS
            stored = connection.execute(text("SELECT name FROM variable WHERE id = :id"), {"id": variable_id}).scalar()
            assert stored == long_name
    finally:
        engine.dispose()
