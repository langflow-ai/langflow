"""Contract tests for the variable (user_id, name) unique index migration."""

import importlib.util
from datetime import datetime, timezone
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.exc import IntegrityError

_MIGRATION_PATH = (
    Path(__file__).parents[3] / "base/langflow/alembic/versions/d769785f99af_add_unique_index_on_variable_user_name.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("variable_user_name_unique_index", _MIGRATION_PATH)
    assert spec is not None
    assert spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def test_variable_unique_index_migration_deduplicates_then_enforces_uniqueness(monkeypatch):
    """Upgrade is repeatable, keeps the earliest row per (user_id, name), and blocks new duplicates."""
    migration = _load_migration()
    engine = sa.create_engine("sqlite://")
    user_a = "11111111-1111-1111-1111-111111111111"
    user_b = "22222222-2222-2222-2222-222222222222"
    with engine.begin() as connection:
        old_variable = sa.Table(
            "variable",
            sa.MetaData(),
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.String(), nullable=False),
            sa.Column("name", sa.String(), nullable=False),
            sa.Column("value", sa.String(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        )
        old_variable.create(connection)
        connection.execute(
            old_variable.insert(),
            [
                # Duplicate pair: the NULL-created_at legacy row is earliest and survives.
                {"id": 1, "user_id": user_a, "name": "OPENAI_API_KEY", "value": "legacy", "created_at": None},
                {
                    "id": 2,
                    "user_id": user_a,
                    "name": "OPENAI_API_KEY",
                    "value": "later-duplicate",
                    "created_at": datetime(2026, 11, 29, tzinfo=timezone.utc),
                },
                # Duplicate pair with real timestamps: the earliest survives.
                {
                    "id": 3,
                    "user_id": user_a,
                    "name": "ANTHROPIC_API_KEY",
                    "value": "earliest",
                    "created_at": datetime(2026, 11, 28, tzinfo=timezone.utc),
                },
                {
                    "id": 4,
                    "user_id": user_a,
                    "name": "ANTHROPIC_API_KEY",
                    "value": "newer-duplicate",
                    "created_at": datetime(2026, 11, 30, tzinfo=timezone.utc),
                },
                # Same name for another user is a different key and survives.
                {
                    "id": 5,
                    "user_id": user_b,
                    "name": "OPENAI_API_KEY",
                    "value": "other-user",
                    "created_at": datetime(2026, 11, 29, tzinfo=timezone.utc),
                },
            ],
        )
        monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(connection)))
        migration.upgrade()
        migration.upgrade()
        variable = sa.Table("variable", sa.MetaData(), autoload_with=connection)
        rows = connection.execute(sa.select(variable).order_by(variable.c.id)).mappings().all()
        assert [(row["user_id"], row["name"], row["value"]) for row in rows] == [
            (user_a, "OPENAI_API_KEY", "legacy"),
            (user_a, "ANTHROPIC_API_KEY", "earliest"),
            (user_b, "OPENAI_API_KEY", "other-user"),
        ]
        inspector = sa.inspect(connection)
        assert "ix_variable_user_id_name" in {index["name"] for index in inspector.get_indexes("variable")}
        assert "uq_variable_user_id_name" in {
            constraint["name"] for constraint in inspector.get_unique_constraints("variable")
        }
        with pytest.raises(IntegrityError):
            connection.execute(
                old_variable.insert().values(
                    id=6, user_id=user_a, name="OPENAI_API_KEY", value="new-duplicate", created_at=None
                )
            )
        migration.downgrade()
        migration.downgrade()
        inspector = sa.inspect(connection)
        assert "ix_variable_user_id_name" not in {index["name"] for index in inspector.get_indexes("variable")}
        assert "uq_variable_user_id_name" not in {
            constraint["name"] for constraint in inspector.get_unique_constraints("variable")
        }
        rows = connection.execute(sa.select(variable).order_by(variable.c.id)).mappings().all()
        assert [row["value"] for row in rows] == ["legacy", "earliest", "other-user"]
    engine.dispose()
