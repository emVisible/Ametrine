"""PA M3: prompt versioning

Revision ID: f2a3b4c5d6e7
Revises: e1f2a3b4c5d6
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f2a3b4c5d6e7"
down_revision: Union[str, Sequence[str], None] = "e1f2a3b4c5d6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSON = postgresql.JSONB(astext_type=sa.Text())
UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "pa_prompt_version",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("scope", sa.String(120), nullable=False, server_default="default"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("base_revision", sa.Integer(), nullable=True),
        sa.Column("content", JSON, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("note", sa.String(200), nullable=False, server_default=""),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("user.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint("scope", "version", name="uq_pa_prompt_scope_version"),
    )
    op.create_index("ix_pa_prompt_version_scope", "pa_prompt_version", ["scope"])


def downgrade() -> None:
    op.drop_table("pa_prompt_version")
