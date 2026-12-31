"""Merge the Fly.io provider and trigger capture migration histories.

Revision ID: c8e4b2f91a6d
Revises: 7c3e91a4b85d, a3d9e61b7c42
Create Date: 2026-12-31

Phase: EXPAND

Join the Fly.io provider merge head with the trigger capture merge head on release-1.15.0.
"""

from collections.abc import Sequence

revision: str = "c8e4b2f91a6d"  # pragma: allowlist secret - Alembic revision
down_revision: str | Sequence[str] | None = (
    "7c3e91a4b85d",
    "a3d9e61b7c42",
)  # pragma: allowlist secret - Alembic revision
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
