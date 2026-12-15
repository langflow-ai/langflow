"""Merge the trigger capture and flow version token migrations.

Revision ID: 4bc129de8f73
Revises: 2c593df76d97, 7ef5ddc25726
Create Date: 2026-12-15

Phase: EXPAND

This revision joins both histories without changing the schema or data.
"""

from collections.abc import Sequence

revision: str = "4bc129de8f73"  # pragma: allowlist secret
down_revision: tuple[str, str] = ("2c593df76d97", "7ef5ddc25726")  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
