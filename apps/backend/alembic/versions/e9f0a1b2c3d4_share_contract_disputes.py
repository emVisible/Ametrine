"""Share contract dispute governance tables.

Revision ID: e9f0a1b2c3d4
Revises: d8e9f0a1b2c3
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e9f0a1b2c3d4"
down_revision: Union[str, Sequence[str], None] = "d8e9f0a1b2c3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID = postgresql.UUID(as_uuid=True)


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    tables = _tables()
    if "share_contract_dispute" not in tables:
        op.create_table(
            "share_contract_dispute",
            sa.Column("id", UUID, primary_key=True),
            sa.Column(
                "contract_id",
                UUID,
                sa.ForeignKey("share_contract.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "opened_by_tenant_id",
                sa.Integer,
                sa.ForeignKey("tenant.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "opened_by_user_id",
                sa.Integer,
                sa.ForeignKey("user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("opened_by_side", sa.String(8), nullable=False),
            sa.Column("kind", sa.String(24), nullable=False, server_default="other"),
            sa.Column("body", sa.Text(), nullable=False, server_default=""),
            sa.Column(
                "requested_remedy", sa.Text(), nullable=False, server_default=""
            ),
            sa.Column("status", sa.String(16), nullable=False, server_default="open"),
            sa.Column("resolution", sa.String(16), nullable=True),
            sa.Column("resolution_note", sa.Text(), nullable=True),
            sa.Column(
                "resolved_by",
                sa.Integer,
                sa.ForeignKey("user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "withdrawn_by",
                sa.Integer,
                sa.ForeignKey("user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
            ),
            sa.Column(
                "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()
            ),
        )
        op.create_index(
            "ix_share_contract_dispute_contract_id",
            "share_contract_dispute",
            ["contract_id"],
        )
        op.create_index(
            "ix_share_contract_dispute_opened_by_tenant_id",
            "share_contract_dispute",
            ["opened_by_tenant_id"],
        )
        op.create_index(
            "ix_share_contract_dispute_contract_status",
            "share_contract_dispute",
            ["contract_id", "status"],
        )
        op.create_index(
            "ix_share_contract_dispute_contract_created",
            "share_contract_dispute",
            ["contract_id", "created_at"],
        )
    if "share_contract_dispute_entry" not in tables:
        op.create_table(
            "share_contract_dispute_entry",
            sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
            sa.Column(
                "dispute_id",
                UUID,
                sa.ForeignKey("share_contract_dispute.id", ondelete="CASCADE"),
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
            sa.Column("author_side", sa.String(8), nullable=False),
            sa.Column(
                "kind", sa.String(16), nullable=False, server_default="statement"
            ),
            sa.Column("body", sa.Text(), nullable=False, server_default=""),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
            ),
        )
        op.create_index(
            "ix_share_contract_dispute_entry_dispute_id",
            "share_contract_dispute_entry",
            ["dispute_id"],
        )
        op.create_index(
            "ix_share_contract_dispute_entry_author_tenant_id",
            "share_contract_dispute_entry",
            ["author_tenant_id"],
        )
        op.create_index(
            "ix_share_contract_dispute_entry_dispute_created",
            "share_contract_dispute_entry",
            ["dispute_id", "created_at"],
        )


def downgrade() -> None:
    tables = _tables()
    if "share_contract_dispute_entry" in tables:
        op.drop_table("share_contract_dispute_entry")
    if "share_contract_dispute" in tables:
        op.drop_table("share_contract_dispute")
