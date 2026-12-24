"""Companion profiles and derived memory embedding cache.

Revision ID: d6a7b8c9d0e1
Revises: c5f6a7b8c9d0
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d6a7b8c9d0e1"
down_revision: Union[str, Sequence[str], None] = "c5f6a7b8c9d0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if "personal_companion" not in tables:
        op.create_table(
            "personal_companion",
            sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False),
            sa.Column("companion_id", sa.String(32), nullable=False),
            sa.Column("name", sa.String(50), nullable=False),
            sa.Column("tagline", sa.String(500), nullable=False, server_default=""),
            sa.Column("color", sa.String(24), nullable=False, server_default="rose"),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
            sa.PrimaryKeyConstraint("tenant_id", "companion_id"),
        )
    if "personal_memory_embedding" not in tables:
        op.create_table(
            "personal_memory_embedding",
            sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenant.id", ondelete="CASCADE"), nullable=False),
            sa.Column(
                "item_id", sa.String(40),
                sa.ForeignKey("personal_memory_item.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("identity", sa.String(160), nullable=False),
            sa.Column("content_hash", sa.String(64), nullable=False),
            sa.Column("dim", sa.Integer(), nullable=False, server_default="0"),
            sa.Column(
                "vector", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
            ),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.PrimaryKeyConstraint("tenant_id", "item_id", "identity"),
        )
        op.create_index(
            "ix_personal_memory_embedding_tenant_identity",
            "personal_memory_embedding",
            ["tenant_id", "identity"],
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if "personal_memory_embedding" in tables:
        op.drop_index("ix_personal_memory_embedding_tenant_identity", table_name="personal_memory_embedding")
        op.drop_table("personal_memory_embedding")
    if "personal_companion" in tables:
        op.drop_table("personal_companion")
