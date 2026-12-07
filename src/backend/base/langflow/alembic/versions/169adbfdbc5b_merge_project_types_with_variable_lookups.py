"""Merge project types with the variable lookup index migration head.

Revision ID: 169adbfdbc5b
Revises: 3bc9ffdf2521, 4efe31d34220
Create Date: 2026-12-01 18:30:00.000000

Phase: EXPAND

Both histories remain intact. This merge adds no schema or data operations.
"""

from collections.abc import Sequence

revision: str = "169adbfdbc5b"  # pragma: allowlist secret
down_revision: tuple[str, str] = ("3bc9ffdf2521", "4efe31d34220")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
