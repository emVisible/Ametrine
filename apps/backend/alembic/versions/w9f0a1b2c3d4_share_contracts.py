"""Cross-tenant ShareContract and wrapped share keys.

Revision ID: w9f0a1b2c3d4
Revises: v8e9f0a1b2c3
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "w9f0a1b2c3d4"
down_revision: Union[str, Sequence[str], None] = "v8e9f0a1b2c3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB(astext_type=sa.Text())


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    tables = _tables()
    if "share_contract" not in tables:
        op.create_table(
            "share_contract",
            sa.Column("id", UUID, primary_key=True),
            sa.Column(
                "owner_tenant_id",
                sa.Integer,
                sa.ForeignKey("tenant.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "grantee_tenant_id",
                sa.Integer,
                sa.ForeignKey("tenant.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "resource_type", sa.String(32), nullable=False, server_default="database"
            ),
            sa.Column("resource_id", sa.String(128), nullable=False),
            sa.Column(
                "mode",
                sa.String(24),
                nullable=False,
                server_default="trusted_local_node",
            ),
            sa.Column(
                "scopes", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")
            ),
            sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
            sa.Column("key_version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "created_by",
                sa.Integer,
                sa.ForeignKey("user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "accepted_by",
                sa.Integer,
                sa.ForeignKey("user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "rejected_by",
                sa.Integer,
                sa.ForeignKey("user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("rejected_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "revoked_by",
                sa.Integer,
                sa.ForeignKey("user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("revoke_reason", sa.String(500), nullable=False, server_default=""),
            sa.Column("ciphertext", sa.Text(), nullable=True),
            sa.Column("ciphertext_sha256", sa.String(64), nullable=True),
            sa.Column(
                "ciphertext_version", sa.Integer(), nullable=False, server_default="0"
            ),
            sa.Column(
                "ciphertext_updated_at", sa.DateTime(timezone=True), nullable=True
            ),
            sa.Column(
                "meta", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        )
        op.create_index(
            "ix_share_contract_owner_tenant_id", "share_contract", ["owner_tenant_id"]
        )
        op.create_index(
            "ix_share_contract_grantee_tenant_id", "share_contract", ["grantee_tenant_id"]
        )
        op.create_index(
            "ix_share_contract_owner_status", "share_contract", ["owner_tenant_id", "status"]
        )
        op.create_index(
            "ix_share_contract_grantee_status", "share_contract", ["grantee_tenant_id", "status"]
        )
        op.create_index(
            "ix_share_contract_resource", "share_contract", ["resource_type", "resource_id"]
        )

    if "share_contract_key" not in tables:
        op.create_table(
            "share_contract_key",
            sa.Column(
                "contract_id",
                UUID,
                sa.ForeignKey("share_contract.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column("version", sa.Integer(), primary_key=True),
            sa.Column("wrapped_key", sa.Text(), nullable=False),
            sa.Column(
                "wrap_scheme", sa.String(32), nullable=False, server_default="tenant_key_wrap"
            ),
            sa.Column(
                "recipient_tenant_id",
                sa.Integer,
                sa.ForeignKey("tenant.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("recipient_key_version", sa.Integer(), nullable=True),
            sa.Column(
                "created_by",
                sa.Integer,
                sa.ForeignKey("user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("revoke_reason", sa.String(200), nullable=True),
            sa.Column(
                "meta", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")
            ),
        )


def downgrade() -> None:
    tables = _tables()
    if "share_contract_key" in tables:
        op.drop_table("share_contract_key")
    if "share_contract" in tables:
        op.drop_table("share_contract")
