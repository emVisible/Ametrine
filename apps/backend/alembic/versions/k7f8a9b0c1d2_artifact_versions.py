"""Artifact versions and recycle bin.

Revision ID: k7f8a9b0c1d2
Revises: j6e7f8a9b0c1
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "k7f8a9b0c1d2"
down_revision: Union[str, Sequence[str], None] = "j6e7f8a9b0c1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("artifact"):
        columns = {col["name"] for col in inspector.get_columns("artifact")}
        if "deleted_at" not in columns:
            op.add_column(
                "artifact",
                sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
            )
        indexes = {idx["name"] for idx in inspector.get_indexes("artifact")}
        if "ix_artifact_deleted_at" not in indexes:
            op.create_index("ix_artifact_deleted_at", "artifact", ["deleted_at"])
    if not inspector.has_table("artifact_version"):
        op.create_table(
            "artifact_version",
            sa.Column("id", UUID, primary_key=True),
            sa.Column(
                "artifact_id",
                UUID,
                sa.ForeignKey("artifact.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "workspace_id",
                UUID,
                sa.ForeignKey("build_workspace.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("path", sa.String(1024), nullable=False),
            sa.Column("size", sa.BigInteger(), nullable=False, server_default="0"),
            sa.Column("sha256", sa.String(64), nullable=False, server_default=""),
            sa.Column("storage_key", sa.String(255), nullable=False, unique=True),
            sa.Column("reason", sa.String(32), nullable=False, server_default="pre_edit"),
            sa.Column("note", sa.String(200), nullable=False, server_default=""),
            sa.Column(
                "created_by",
                sa.Integer(),
                sa.ForeignKey("user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
            ),
        )
        op.create_index(
            "ix_artifact_version_artifact_id", "artifact_version", ["artifact_id"]
        )
        op.create_index(
            "ix_artifact_version_workspace_id", "artifact_version", ["workspace_id"]
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("artifact_version"):
        op.drop_table("artifact_version")
    if inspector.has_table("artifact"):
        indexes = {idx["name"] for idx in inspector.get_indexes("artifact")}
        if "ix_artifact_deleted_at" in indexes:
            op.drop_index("ix_artifact_deleted_at", table_name="artifact")
        columns = {col["name"] for col in inspector.get_columns("artifact")}
        if "deleted_at" in columns:
            op.drop_column("artifact", "deleted_at")
