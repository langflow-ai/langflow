"""Stamp a version token on every flow that has none.

Revision ID: 2c593df76d97
Revises: 4efe31d34220
Create Date: 2026-12-09

Phase: MIGRATE

A save is checked against the flow's version token only when the row has one.
Flows written before tokens existed, and flows that startup loading created
without one, kept NULL, so every save over them went through unchecked and could
replace an edit made elsewhere. Each such row gets its own random token here,
and the Flow model stamps one on every new row from now on. Rows that already
have a token keep it.

The tokens are generated in Python because SQLite has no UUID function.

Downgrade is a no-op: once stamped, a backfilled token cannot be told apart from
one written at runtime, and the previous release reads either the same way.
"""

from collections.abc import Sequence
from uuid import uuid4

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "2c593df76d97"  # pragma: allowlist secret
down_revision: str | None = "4efe31d34220"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    conn = op.get_bind()
    # The id is untyped so each row is matched exactly as stored, whatever text form SQLite holds it in.
    flow = sa.table("flow", sa.column("id"), sa.column("version_token", sa.Uuid()))
    stamp = (
        flow.update()
        .where(flow.c.id == sa.bindparam("row_id"))
        .where(flow.c.version_token.is_(None))
        .values(version_token=sa.bindparam("token"))
    )
    row_ids = conn.execute(sa.select(flow.c.id).where(flow.c.version_token.is_(None))).scalars().all()
    if row_ids:
        conn.execute(stamp, [{"row_id": row_id, "token": uuid4()} for row_id in row_ids])


def downgrade() -> None:
    # Irreversible by design: nothing records which rows were NULL before the upgrade.
    return
