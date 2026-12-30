"""Share contract proposals for project write collaboration.

Revision ID: c7d8e9f0a1b2
Revises: b6c7d8e9f0a1
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c7d8e9f0a1b2"
down_revision: Union[str, Sequence[str], None] = "b6c7d8e9f0a1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID = postgresql.UUID(as_uuid=True)


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if "share_contract_proposal" in _tables():
        return
    op.create_table(
        "share_contract_proposal",
        sa.Column("id", UUID, primary_key=True),
        sa.Column(
            "contract_id",
            UUID,
            sa.ForeignKey("share_contract.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "author_tenant_id",
            sa.Integer,
            sa.ForeignKey("tenant.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "author_user_id",
            sa.Integer,
            sa.ForeignKey("user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("kind", sa.String(24), nullable=False, server_default="note"),
        sa.Column("text", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(16), nullable=False, server_default="open"),
        sa.Column(
            "resolved_by",
            sa.Integer,
            sa.ForeignKey("user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("applied_log_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()
        ),
    )
    op.create_index(
        "ix_share_contract_proposal_contract_id",
        "share_contract_proposal",
        ["contract_id"],
    )
    op.create_index(
        "ix_share_contract_proposal_author_tenant_id",
        "share_contract_proposal",
        ["author_tenant_id"],
    )
    op.create_index(
        "ix_share_contract_proposal_contract_status",
        "share_contract_proposal",
        ["contract_id", "status"],
    )
    op.create_index(
        "ix_share_contract_proposal_contract_created",
        "share_contract_proposal",
        ["contract_id", "created_at"],
    )


def downgrade() -> None:
    if "share_contract_proposal" in _tables():
        op.drop_table("share_contract_proposal")
