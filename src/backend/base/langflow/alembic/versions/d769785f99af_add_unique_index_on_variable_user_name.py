"""Deduplicate variables per user, then enforce a unique (user_id, name) key.

Revision ID: d769785f99af
Revises: a09a699afb52
Create Date: 2026-11-30

Phase: EXPAND

Startup imports one environment variable per (user_id, name) lookup, and the
variable table had no index on those columns, so every lookup was a full
table scan. Agentic variables could also be inserted twice, so the same
(user_id, name) accumulated duplicate rows across restarts.

Deduplication runs before the unique constraint is created: existing
deployments already hold duplicate rows, and creating the constraint first
would fail the migration. For each (user_id, name) the earliest row
(created_at, then id) is kept and the rest are deleted.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from langflow.utils import migration

revision: str = "d769785f99af"  # pragma: allowlist secret
down_revision: str | None = "a09a699afb52"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "variable"
_INDEX = "ix_variable_user_id_name"
_CONSTRAINT = "uq_variable_user_id_name"


def _deduplicate_variables(conn) -> None:
    """Keep the earliest row per (user_id, name); delete the rest."""
    variable = sa.table(
        _TABLE,
        sa.column("id"),
        sa.column("user_id"),
        sa.column("name"),
        sa.column("created_at"),
    )
    ranked = (
        sa.select(
            variable.c.id,
            sa.func.row_number()
            .over(
                partition_by=[variable.c.user_id, variable.c.name],
                order_by=[sa.nullsfirst(variable.c.created_at), variable.c.id],
            )
            .label("rn"),
        )
        .select_from(variable)
        .subquery()
    )
    conn.execute(sa.delete(variable).where(variable.c.id.in_(sa.select(ranked.c.id).where(ranked.c.rn > 1))))


def upgrade() -> None:
    """Remove duplicate variables, then add the lookup index and unique key."""
    conn = op.get_bind()
    if not migration.table_exists(_TABLE, conn):
        return
    _deduplicate_variables(conn)
    inspector = sa.inspect(conn)
    index_names = {index["name"] for index in inspector.get_indexes(_TABLE)}
    constraint_names = {constraint["name"] for constraint in inspector.get_unique_constraints(_TABLE)}
    with op.batch_alter_table(_TABLE, schema=None) as batch_op:
        if _INDEX not in index_names:
            batch_op.create_index(_INDEX, ["user_id", "name"], unique=False)
        if _CONSTRAINT not in constraint_names:
            batch_op.create_unique_constraint(_CONSTRAINT, ["user_id", "name"])


def downgrade() -> None:
    """Remove the unique key and lookup index without touching stored values."""
    conn = op.get_bind()
    if not migration.table_exists(_TABLE, conn):
        return
    inspector = sa.inspect(conn)
    index_names = {index["name"] for index in inspector.get_indexes(_TABLE)}
    constraint_names = {constraint["name"] for constraint in inspector.get_unique_constraints(_TABLE)}
    with op.batch_alter_table(_TABLE, schema=None) as batch_op:
        if _CONSTRAINT in constraint_names:
            batch_op.drop_constraint(_CONSTRAINT, type_="unique")
        if _INDEX in index_names:
            batch_op.drop_index(_INDEX)
