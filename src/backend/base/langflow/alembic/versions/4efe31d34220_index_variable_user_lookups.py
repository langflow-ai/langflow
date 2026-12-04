"""Index variable lookups by owner.

Startup imports each environment variable with one ``WHERE user_id = ? AND name = ?`` lookup per user and
name, and flows resolve global variables the same way. The table had only its primary key, so every lookup
read the whole table: with 510 users, 58 environment variables and 74k rows, startup took minutes.

The index covers user_id alone. The name column has no length limit, and PostgreSQL rejects a B-tree entry
above about 2,700 bytes, so an existing long name would fail the index build and stop startup. One user's
variables are few, so the lookup filters them by name after the index scan.

Not unique: existing duplicate rows are left as they are, so the upgrade needs no data change.
Additive only. Creating an index carries no data with it, and the down path drops it again.

Revision ID: 4efe31d34220
Revises: 5cddf0859de4
Create Date: 2026-11-30

Phase: EXPAND
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "4efe31d34220"  # pragma: allowlist secret
down_revision: str | None = "5cddf0859de4"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "variable"
_INDEX = "ix_variable_user_id"


def _existing_indexes(conn) -> set[str] | None:
    inspector = sa.inspect(conn)
    if _TABLE not in inspector.get_table_names():
        return None
    return {index["name"] for index in inspector.get_indexes(_TABLE)}


def upgrade() -> None:
    existing = _existing_indexes(op.get_bind())
    if existing is not None and _INDEX not in existing:
        op.create_index(_INDEX, _TABLE, ["user_id"])


def downgrade() -> None:
    existing = _existing_indexes(op.get_bind())
    if existing is not None and _INDEX in existing:
        op.drop_index(_INDEX, table_name=_TABLE)
