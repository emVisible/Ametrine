"""build session management + durable input queue

Revision ID: b7e2c4d8f1a3
Revises: a9b0c1d2e3f4
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b7e2c4d8f1a3"
down_revision: Union[str, Sequence[str], None] = "a9b0c1d2e3f4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "build_session",
        sa.Column("pinned", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column(
        "build_session",
        sa.Column("archived", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column(
        "build_session",
        sa.Column("auto_title", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.create_table(
        "build_input",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("mode", sa.String(length=16), nullable=False, server_default="queue"),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="pending"),
        sa.Column("text", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "attachments",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=True,
        ),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "meta",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.ForeignKeyConstraint(["session_id"], ["build_session.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["run_id"], ["build_run.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_build_input_session_id", "build_input", ["session_id"])
    op.create_index("ix_build_input_run_id", "build_input", ["run_id"])
    op.create_index("ix_build_input_status", "build_input", ["status"])
    op.create_index(
        "ix_build_input_session_status", "build_input", ["session_id", "status"]
    )


def downgrade() -> None:
    op.drop_index("ix_build_input_session_status", table_name="build_input")
    op.drop_index("ix_build_input_status", table_name="build_input")
    op.drop_index("ix_build_input_run_id", table_name="build_input")
    op.drop_index("ix_build_input_session_id", table_name="build_input")
    op.drop_table("build_input")
    op.drop_column("build_session", "auto_title")
    op.drop_column("build_session", "archived")
    op.drop_column("build_session", "pinned")
