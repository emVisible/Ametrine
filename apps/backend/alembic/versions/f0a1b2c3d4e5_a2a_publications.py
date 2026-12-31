"""A2A public agent publication table.

Revision ID: f0a1b2c3d4e5
Revises: e9f0a1b2c3d4
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f0a1b2c3d4e5"
down_revision: Union[str, Sequence[str], None] = "e9f0a1b2c3d4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID = postgresql.UUID(as_uuid=True)


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if "a2a_agent_publication" in _tables():
        return
    op.create_table(
        "a2a_agent_publication",
        sa.Column("id", UUID, primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Integer,
            sa.ForeignKey("tenant.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("agent_id", sa.String(32), nullable=False),
        sa.Column("public_id", sa.String(32), nullable=False),
        sa.Column(
            "enabled", sa.Boolean, nullable=False, server_default=sa.text("true")
        ),
        sa.Column(
            "created_by",
            sa.Integer,
            sa.ForeignKey("user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "tenant_id", "agent_id", name="uq_a2a_publication_tenant_agent"
        ),
    )
    op.create_index(
        "ix_a2a_agent_publication_tenant_id",
        "a2a_agent_publication",
        ["tenant_id"],
    )
    op.create_index(
        "ix_a2a_agent_publication_public_id",
        "a2a_agent_publication",
        ["public_id"],
        unique=True,
    )
    op.create_index(
        "ix_a2a_publication_enabled", "a2a_agent_publication", ["enabled"]
    )


def downgrade() -> None:
    if "a2a_agent_publication" in _tables():
        op.drop_table("a2a_agent_publication")
