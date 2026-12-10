"""Add agent_profile table for the Agents hub.

Revision ID: b3d5f7a9c1e2
Revises: f5a7b9c2d4e6
Phase: EXPAND
Safe to rollback: YES (only agent hub persona metadata is lost)
Services compatible: Older versions ignore the additional table.
"""

import sqlalchemy as sa
from alembic import op

revision = "b3d5f7a9c1e2"  # pragma: allowlist secret - Alembic revision
down_revision = "f5a7b9c2d4e6"  # pragma: allowlist secret - Alembic revision
branch_labels = None
depends_on = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("agent_profile"):
        return
    op.create_table(
        "agent_profile",
        sa.Column("flow_id", sa.Uuid(), sa.ForeignKey("flow.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("display_name", sa.String(80), nullable=True),
        sa.Column("tagline", sa.String(160), nullable=True),
        sa.Column("avatar_picture", sa.String(255), nullable=True),
        sa.Column("greeting", sa.Text(), nullable=True),
        sa.Column("starter_prompts", sa.JSON(), nullable=True),
        sa.Column("pinned", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("hidden", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_agent_profile_user_id", "agent_profile", ["user_id"])


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("agent_profile"):
        op.drop_table("agent_profile")
