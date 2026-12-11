"""Record the windows in which a builder listens for a real trigger event.

One new table, ``trigger_capture``. Each row is one listening window on one
trigger: when it started and expires, how it ended, and which ledger row became
the selected sample. A partial unique index keeps at most one window open per
trigger on both SQLite and PostgreSQL.

Additive only. No existing row changes, and the down path drops the table.

Revision ID: 7ef5ddc25726
Revises: 4efe31d34220
Create Date: 2026-12-09

Phase: EXPAND
Safe to rollback: YES (captures are build-time records; dropping them loses no ledger rows)
Services compatible: Older versions ignore this additional table.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "7ef5ddc25726"  # pragma: allowlist secret
down_revision: str | None = "4efe31d34220"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "trigger_capture"
_MODES = "'observe', 'sample_only'"
_STATES = "'listening', 'captured', 'canceled', 'timed_out', 'failed'"


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(_TABLE):
        # The test harness initializes SQLModel metadata before running the
        # migration; a real pre-upgrade database has no such table.
        return
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("trigger_id", sa.Uuid(), nullable=False),
        sa.Column("started_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="listening"),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("disarmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("restore_state", sa.String(24), nullable=True),
        sa.Column("event_id", sa.Uuid(), nullable=True),
        sa.Column("end_reason", sa.String(64), nullable=True),
        sa.ForeignKeyConstraint(["trigger_id"], ["trigger.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["started_by_user_id"], ["user.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["event_id"], ["trigger_event.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(f"mode IN ({_MODES})", name=op.f("ck_trigger_capture_mode")),
        sa.CheckConstraint(f"state IN ({_STATES})", name=op.f("ck_trigger_capture_state")),
    )
    op.create_index("ix_trigger_capture_trigger_id", _TABLE, ["trigger_id"])
    op.create_index("ix_trigger_capture_state_expires", _TABLE, ["state", "expires_at"])
    # Partial: any number of ended captures, at most one open one per trigger.
    op.create_index(
        "uq_trigger_capture_open",
        _TABLE,
        ["trigger_id"],
        unique=True,
        sqlite_where=sa.text("state = 'listening'"),
        postgresql_where=sa.text("state = 'listening'"),
    )


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(_TABLE):
        op.drop_table(_TABLE)
