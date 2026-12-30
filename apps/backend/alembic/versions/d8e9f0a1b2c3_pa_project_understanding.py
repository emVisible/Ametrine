"""PA project understanding cluster projection table.

Revision ID: d8e9f0a1b2c3
Revises: c7d8e9f0a1b2
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d8e9f0a1b2c3"
down_revision: Union[str, Sequence[str], None] = "c7d8e9f0a1b2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB(astext_type=sa.Text())


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if "pa_project_understanding" in _tables():
        return
    op.create_table(
        "pa_project_understanding",
        sa.Column("id", UUID, primary_key=True),
        sa.Column(
            "workspace_id",
            UUID,
            sa.ForeignKey("build_workspace.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "source_log_id",
            sa.BigInteger,
            sa.ForeignKey("pa_project_log.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("text", sa.Text(), nullable=False, server_default=""),
        sa.Column("scope", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("evidence", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("depends_on", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column(
            "status", sa.String(16), nullable=False, server_default="candidate"
        ),
        sa.Column(
            "verification", sa.String(16), nullable=False, server_default="inferred"
        ),
        sa.Column(
            "origin", sa.String(16), nullable=False, server_default="manual"
        ),
        sa.Column("model_meta", JSONB, nullable=True),
        sa.Column(
            "created_by",
            sa.Integer,
            sa.ForeignKey("user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "confirmed_by",
            sa.Integer,
            sa.ForeignKey("user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("superseded_by", UUID, nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("invalid_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stale_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stale_reason", sa.Text(), nullable=True),
    )
    op.create_index(
        "ix_pa_project_understanding_workspace_status",
        "pa_project_understanding",
        ["workspace_id", "status"],
    )
    op.create_index(
        "ix_pa_project_understanding_workspace_kind",
        "pa_project_understanding",
        ["workspace_id", "kind"],
    )
    op.create_index(
        "ix_pa_project_understanding_workspace_stale",
        "pa_project_understanding",
        ["workspace_id", "stale_at"],
    )


def downgrade() -> None:
    if "pa_project_understanding" in _tables():
        op.drop_table("pa_project_understanding")
