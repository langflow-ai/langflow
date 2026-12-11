"""The upgrade gives every flow without a version token its own, and keeps existing tokens.

A save is checked against the row's token only when there is one, so a flow left NULL saves unchecked.

Runs on sqlite and (when configured) postgres.
"""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from alembic import command
from sqlalchemy import create_engine, text

from .test_migration_execution import _engine_url, _make_alembic_cfg, db_url  # noqa: F401

_PREVIOUS_REVISION = "4efe31d34220"  # pragma: allowlist secret


def _uuid(connection, value: uuid.UUID) -> str:
    return value.hex if connection.dialect.name == "sqlite" else str(value)


def _insert_flow(connection, token: uuid.UUID | None) -> str:
    flow_id = _uuid(connection, uuid.uuid4())
    connection.execute(
        text("INSERT INTO flow (id, name, version_token) VALUES (:id, :name, :token)"),
        {"id": flow_id, "name": f"flow-{flow_id}", "token": None if token is None else _uuid(connection, token)},
    )
    return flow_id


def _tokens(connection) -> dict[str, uuid.UUID | None]:
    rows = connection.execute(text("SELECT id, version_token FROM flow")).all()
    return {
        _uuid(connection, uuid.UUID(str(flow_id))): None if token is None else uuid.UUID(str(token))
        for flow_id, token in rows
    }


def test_upgrade_stamps_a_distinct_token_on_each_tokenless_flow_and_keeps_existing_ones(db_url):  # noqa: F811
    alembic_cfg = _make_alembic_cfg(db_url)
    command.upgrade(alembic_cfg, _PREVIOUS_REVISION)
    existing = uuid.uuid4()
    engine = create_engine(_engine_url(db_url))
    try:
        with engine.begin() as connection:
            tokenless = [_insert_flow(connection, None) for _ in range(3)]
            tokened = _insert_flow(connection, existing)

        command.upgrade(alembic_cfg, "head")

        with engine.connect() as connection:
            tokens = _tokens(connection)
        stamped = [tokens[flow_id] for flow_id in tokenless]
        assert None not in stamped
        assert all(token.version == 4 for token in stamped)
        assert len(set(stamped)) == len(stamped)
        assert tokens[tokened] == existing
        # Saves look a row up by its token bound as a Uuid, so a token stored in another text form never matches.
        by_token = text("SELECT id FROM flow WHERE version_token = :token").bindparams(
            sa.bindparam("token", type_=sa.Uuid())
        )
        with engine.connect() as connection:
            assert all(connection.execute(by_token, {"token": token}).scalar() is not None for token in stamped)

        # Nothing records which rows were NULL, so the downgrade leaves every token in place.
        command.downgrade(alembic_cfg, _PREVIOUS_REVISION)
        with engine.connect() as connection:
            assert _tokens(connection) == tokens
    finally:
        engine.dispose()
