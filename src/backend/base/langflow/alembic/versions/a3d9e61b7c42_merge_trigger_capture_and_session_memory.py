"""Merge the trigger capture and session memory migration histories.

Revision ID: a3d9e61b7c42
Revises: 2588178406cc, 4bc129de8f73
Create Date: 2026-12-21

Phase: EXPAND

This revision joins both histories without changing the schema or data.
"""

from collections.abc import Sequence

revision: str = "a3d9e61b7c42"  # pragma: allowlist secret
down_revision: tuple[str, str] = ("2588178406cc", "4bc129de8f73")  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
