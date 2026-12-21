"""Merge the session memory and flow version token migration histories.

Revision ID: 2588178406cc
Revises: 2c593df76d97, 9b9248669aad
Create Date: 2026-12-17

Phase: EXPAND

Join the session memory state table with the release's flow version token backfill.
"""

from collections.abc import Sequence

revision: str = "2588178406cc"  # pragma: allowlist secret - Alembic revision
down_revision: str | Sequence[str] | None = (
    "2c593df76d97",
    "9b9248669aad",
)  # pragma: allowlist secret - Alembic revision
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
