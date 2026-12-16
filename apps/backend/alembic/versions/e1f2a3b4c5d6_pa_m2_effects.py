"""PA M2: durable effect/outbox queue

Revision ID: e1f2a3b4c5d6
Revises: d9e4f6a1b3c5
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e1f2a3b4c5d6"
down_revision: Union[str, Sequence[str], None] = "d9e4f6a1b3c5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSON = postgresql.JSONB(astext_type=sa.Text())
UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "pa_effect",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("task_id", UUID, nullable=True),
        sa.Column("kind", sa.String(32), nullable=False, server_default="effect"),
        sa.Column("dedupe_key", sa.String(255), nullable=False),
        sa.Column("payload", JSON, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("available_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("dedupe_key", name="uq_pa_effect_dedupe"),
    )
    op.create_index("ix_pa_effect_user_id", "pa_effect", ["user_id"])
    op.create_index("ix_pa_effect_task_id", "pa_effect", ["task_id"])
    op.create_index("ix_pa_effect_status", "pa_effect", ["status"])
    op.create_index("ix_pa_effect_dedupe_key", "pa_effect", ["dedupe_key"])


def downgrade() -> None:
    op.drop_table("pa_effect")
