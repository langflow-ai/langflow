"""Add artifact + artifact_version schema (Playground Artifacts).

Revision ID: pa1b2c3d4e5f
Revises: b7c9d1e3f508
Create Date: 2026-11-30 09:00:00.000000

Phase: EXPAND
Safe to rollback: YES (two new tables, nothing else is touched).
Services compatible: All versions — older services never read these tables.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from langflow.utils import migration
from sqlmodel.sql.sqltypes import AutoString

# revision identifiers, used by Alembic.
revision: str = "pa1b2c3d4e5f"  # pragma: allowlist secret
down_revision: str | None = "b7c9d1e3f508"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ARTIFACT_TABLE = "artifact"
VERSION_TABLE = "artifact_version"

# Allow-list for ``artifact.kind``. Keep in sync with ``ArtifactKind``
# (services/database/models/artifact/model.py).
ARTIFACT_KIND_VALUES = ("html", "markdown", "svg", "mermaid", "code")


def upgrade() -> None:
    conn = op.get_bind()

    if not migration.table_exists(ARTIFACT_TABLE, conn):
        kind_values = ", ".join(f"'{value}'" for value in ARTIFACT_KIND_VALUES)
        op.create_table(
            ARTIFACT_TABLE,
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("key", AutoString(length=128), nullable=False),
            sa.Column("title", AutoString(length=255), nullable=False),
            sa.Column("kind", AutoString(), nullable=False),
            sa.Column("language", AutoString(length=32), nullable=True),
            sa.Column("user_id", sa.Uuid(), nullable=False),
            # Nullable with SET NULL: a public or virtual playground run may carry a
            # flow id that has no ``flow`` row, and an artifact outlives its flow.
            sa.Column("flow_id", sa.Uuid(), nullable=True),
            sa.Column("latest_version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.PrimaryKeyConstraint("id", name=op.f("pk_artifact")),
            # One artifact per (owner, key): the identity the playground addresses and
            # revises by. Also the constraint the create path races against.
            sa.UniqueConstraint("user_id", "key", name="uq_artifact_user_key"),
            sa.ForeignKeyConstraint(["user_id"], ["user.id"], name="fk_artifact_user_id_user", ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["flow_id"], ["flow.id"], name="fk_artifact_flow_id_flow", ondelete="SET NULL"),
            sa.CheckConstraint(f"kind IN ({kind_values})", name=op.f("ck_artifact_kind")),
            sa.CheckConstraint("latest_version >= 1", name=op.f("ck_artifact_latest_version")),
        )
        with op.batch_alter_table(ARTIFACT_TABLE, schema=None) as batch_op:
            batch_op.create_index(batch_op.f("ix_artifact_key"), ["key"], unique=False)
            batch_op.create_index(batch_op.f("ix_artifact_user_id"), ["user_id"], unique=False)
            batch_op.create_index(batch_op.f("ix_artifact_flow_id"), ["flow_id"], unique=False)
            # The gallery lists by ``updated_at DESC``.
            batch_op.create_index(batch_op.f("ix_artifact_updated_at"), ["updated_at"], unique=False)

    if not migration.table_exists(VERSION_TABLE, conn):
        op.create_table(
            VERSION_TABLE,
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("artifact_id", sa.Uuid(), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("content", sa.Text(), nullable=False),
            sa.Column("size_bytes", sa.Integer(), nullable=False),
            sa.Column("session_id", AutoString(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.PrimaryKeyConstraint("id", name=op.f("pk_artifact_version")),
            # Backs the conditional-UPDATE version claim: even if two writers both
            # believed they claimed version N, only one row can carry it.
            sa.UniqueConstraint("artifact_id", "version", name="uq_artifact_version_number"),
            sa.ForeignKeyConstraint(
                ["artifact_id"],
                [f"{ARTIFACT_TABLE}.id"],
                name="fk_artifact_version_artifact_id_artifact",
                ondelete="CASCADE",
            ),
            sa.CheckConstraint("version >= 1", name=op.f("ck_artifact_version_number")),
        )
        with op.batch_alter_table(VERSION_TABLE, schema=None) as batch_op:
            batch_op.create_index(batch_op.f("ix_artifact_version_artifact_id"), ["artifact_id"], unique=False)


def downgrade() -> None:
    conn = op.get_bind()

    if migration.table_exists(VERSION_TABLE, conn):
        with op.batch_alter_table(VERSION_TABLE, schema=None) as batch_op:
            batch_op.drop_index(batch_op.f("ix_artifact_version_artifact_id"))
        op.drop_table(VERSION_TABLE)

    if migration.table_exists(ARTIFACT_TABLE, conn):
        with op.batch_alter_table(ARTIFACT_TABLE, schema=None) as batch_op:
            batch_op.drop_index(batch_op.f("ix_artifact_updated_at"))
            batch_op.drop_index(batch_op.f("ix_artifact_flow_id"))
            batch_op.drop_index(batch_op.f("ix_artifact_user_id"))
            batch_op.drop_index(batch_op.f("ix_artifact_key"))
        op.drop_table(ARTIFACT_TABLE)
