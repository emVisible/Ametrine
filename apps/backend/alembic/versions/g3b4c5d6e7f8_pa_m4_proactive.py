"""PA M4: proactive sources/triggers and policy

Revision ID: g3b4c5d6e7f8
Revises: f2a3b4c5d6e7
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "g3b4c5d6e7f8"
down_revision: Union[str, Sequence[str], None] = "f2a3b4c5d6e7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSON = postgresql.JSONB(astext_type=sa.Text())
UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "pa_source",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False, server_default="file"),
        sa.Column("title", sa.String(200), nullable=False, server_default=""),
        sa.Column("config", JSON, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("status", sa.String(16), nullable=False, server_default="ready"),
        sa.Column("health", JSON, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("cursor", JSON, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("last_polled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_pa_source_user_id", "pa_source", ["user_id"])
    op.create_index("ix_pa_source_status", "pa_source", ["status"])

    op.create_table(
        "pa_trigger",
        sa.Column("id", sa.String(255), primary_key=True),
        sa.Column("source_id", UUID, sa.ForeignKey("pa_source.id", ondelete="CASCADE"), nullable=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False, server_default="file"),
        sa.Column("title", sa.String(255), nullable=False, server_default=""),
        sa.Column("text", sa.Text(), nullable=False, server_default=""),
        sa.Column("actor", sa.String(120), nullable=False, server_default="source"),
        sa.Column("refs", JSON, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("meta", JSON, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("cursor", sa.String(255), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="new"),
        sa.Column("policy_version", sa.Integer(), nullable=True),
        sa.Column("task_id", UUID, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_pa_trigger_source_id", "pa_trigger", ["source_id"])
    op.create_index("ix_pa_trigger_user_id", "pa_trigger", ["user_id"])
    op.create_index("ix_pa_trigger_status", "pa_trigger", ["status"])
    op.create_index("ix_pa_trigger_task_id", "pa_trigger", ["task_id"])

    op.create_table(
        "pa_policy",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("allowed", JSON, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("rules", JSON, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("accept_mode", sa.String(16), nullable=False, server_default="observe"),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("note", sa.String(200), nullable=False, server_default=""),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("user.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint("user_id", "version", name="uq_pa_policy_user_version"),
    )
    op.create_index("ix_pa_policy_user_id", "pa_policy", ["user_id"])


def downgrade() -> None:
    op.drop_table("pa_policy")
    op.drop_table("pa_trigger")
    op.drop_table("pa_source")
