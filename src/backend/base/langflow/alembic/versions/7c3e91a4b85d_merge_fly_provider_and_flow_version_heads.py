"""Merge the Fly.io provider key and flow version migration histories.

Revision ID: 7c3e91a4b85d
Revises: 2588178406cc, f1e0a2b3c4d5
Create Date: 2026-12-24

Phase: EXPAND

Join the Fly.io deployment provider key with the release's session memory and flow version merge.
"""

from collections.abc import Sequence

revision: str = "7c3e91a4b85d"  # pragma: allowlist secret - Alembic revision
down_revision: str | Sequence[str] | None = (
    "2588178406cc",
    "f1e0a2b3c4d5",
)  # pragma: allowlist secret - Alembic revision
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
