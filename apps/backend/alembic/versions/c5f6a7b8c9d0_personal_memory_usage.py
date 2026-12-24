"""Daily per-user memory LLM usage counters.

Revision ID: c5f6a7b8c9d0
Revises: b4e5f6a7b8c9
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c5f6a7b8c9d0"
down_revision: Union[str, Sequence[str], None] = "b4e5f6a7b8c9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "personal_memory_usage" not in set(inspector.get_table_names()):
        op.create_table(
            "personal_memory_usage",
            sa.Column(
                "tenant_id",
                sa.Integer(),
                sa.ForeignKey("tenant.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("user.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("day", sa.String(10), nullable=False),
            sa.Column("llm_calls", sa.Integer(), nullable=False, server_default="0"),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.PrimaryKeyConstraint("tenant_id", "user_id", "day"),
        )
        op.create_index(
            "ix_personal_memory_usage_day",
            "personal_memory_usage",
            ["user_id", "day"],
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "personal_memory_usage" in set(inspector.get_table_names()):
        op.drop_index("ix_personal_memory_usage_day", table_name="personal_memory_usage")
        op.drop_table("personal_memory_usage")
