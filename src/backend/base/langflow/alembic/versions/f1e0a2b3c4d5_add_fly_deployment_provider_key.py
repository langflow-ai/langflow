"""add fly to deployment_provider_key_enum

Revision ID: f1e0a2b3c4d5
Revises: 4efe31d34220
Create Date: 2026-12-13 00:00:00.000000

Phase: EXPAND

Adds the ``fly`` value to ``deployment_provider_key_enum`` so provider
accounts for the Fly.io deployment adapter can be stored.

PostgreSQL needs ``ALTER TYPE ... ADD VALUE``. It cannot run inside a
transaction block on older PostgreSQL versions, so it runs in an autocommit
block. SQLite stores the enum as a plain string column, so there is nothing
to change there.

The downgrade is a no-op: PostgreSQL cannot drop an enum value, and rows may
already use it.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f1e0a2b3c4d5"  # pragma: allowlist secret
down_revision: str | None = "4efe31d34220"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PROVIDER_KEY_ENUM_NAME = "deployment_provider_key_enum"
FLY_PROVIDER_KEY = "fly"


def upgrade() -> None:
    conn = op.get_bind()
    if conn.dialect.name != "postgresql":
        return
    with op.get_context().autocommit_block():
        op.execute(f"ALTER TYPE {PROVIDER_KEY_ENUM_NAME} ADD VALUE IF NOT EXISTS '{FLY_PROVIDER_KEY}'")


def downgrade() -> None:
    pass
