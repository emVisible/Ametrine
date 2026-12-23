"""Offline authz packs, sync op-log/documents, tenant/space key hierarchy.

Revision ID: v8e9f0a1b2c3
Revises: u7d8e9f0a1b2
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "v8e9f0a1b2c3"
down_revision: Union[str, Sequence[str], None] = "u7d8e9f0a1b2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB(astext_type=sa.Text())


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    tables = _tables()
    if "offline_authz_pack" not in tables:
        op.create_table(
            "offline_authz_pack",
            sa.Column("jti", sa.String(64), primary_key=True),
            sa.Column(
                "user_id",
                sa.Integer,
                sa.ForeignKey("user.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "tenant_id",
                sa.Integer,
                sa.ForeignKey("tenant.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "device_id",
                UUID,
                sa.ForeignKey("device.id", ondelete="CASCADE"),
                nullable=True,
            ),
            sa.Column(
                "scopes", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")
            ),
            sa.Column("acl_epoch", sa.Integer(), nullable=False, server_default="0"),
            sa.Column(
                "user_token_version", sa.Integer(), nullable=False, server_default="0"
            ),
            sa.Column("device_key_version", sa.Integer(), nullable=True),
            sa.Column("issued_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("revoke_reason", sa.String(200), nullable=True),
            sa.Column(
                "created_by",
                sa.Integer,
                sa.ForeignKey("user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "meta", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")
            ),
        )
        op.create_index("ix_offline_authz_pack_user_id", "offline_authz_pack", ["user_id"])
        op.create_index("ix_offline_authz_pack_tenant_id", "offline_authz_pack", ["tenant_id"])
        op.create_index("ix_offline_authz_pack_device_id", "offline_authz_pack", ["device_id"])
        op.create_index("ix_offline_pack_user_exp", "offline_authz_pack", ["user_id", "expires_at"])
        op.create_index("ix_offline_pack_tenant", "offline_authz_pack", ["tenant_id", "revoked_at"])

    if "offline_document" not in tables:
        op.create_table(
            "offline_document",
            sa.Column("id", UUID, primary_key=True),
            sa.Column(
                "tenant_id",
                sa.Integer,
                sa.ForeignKey("tenant.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "owner_user_id",
                sa.Integer,
                sa.ForeignKey("user.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("title", sa.String(200), nullable=False, server_default=""),
            sa.Column("body", sa.Text(), nullable=False, server_default=""),
            sa.Column(
                "tags", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")
            ),
            sa.Column(
                "revisions", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.Column(
                "meta", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")
            ),
        )
        op.create_index("ix_offline_document_tenant_id", "offline_document", ["tenant_id"])
        op.create_index("ix_offline_document_owner_user_id", "offline_document", ["owner_user_id"])

    if "offline_operation" not in tables:
        op.create_table(
            "offline_operation",
            sa.Column("id", UUID, primary_key=True),
            sa.Column("op_id", sa.String(64), nullable=False),
            sa.Column(
                "tenant_id",
                sa.Integer,
                sa.ForeignKey("tenant.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("doc_id", UUID, nullable=False),
            sa.Column(
                "user_id",
                sa.Integer,
                sa.ForeignKey("user.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("device_id", UUID, nullable=True),
            sa.Column("pack_jti", sa.String(64), nullable=True),
            sa.Column("replica_id", sa.String(64), nullable=False, server_default="web"),
            sa.Column("kind", sa.String(16), nullable=False, server_default="set"),
            sa.Column("field", sa.String(16), nullable=True),
            sa.Column("value", JSONB, nullable=True),
            sa.Column("base_op_id", sa.String(64), nullable=True),
            sa.Column("clock", sa.BigInteger(), nullable=True),
            sa.Column("client_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("received_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.Column("status", sa.String(16), nullable=False, server_default="accepted"),
            sa.Column("reason", sa.String(200), nullable=True),
            sa.Column("conflict", JSONB, nullable=True),
            sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("resolution", sa.String(16), nullable=True),
            sa.UniqueConstraint("tenant_id", "op_id", name="uq_offline_op_tenant_op"),
        )
        op.create_index("ix_offline_operation_tenant_id", "offline_operation", ["tenant_id"])
        op.create_index("ix_offline_operation_user_id", "offline_operation", ["user_id"])
        op.create_index("ix_offline_operation_pack_jti", "offline_operation", ["pack_jti"])
        op.create_index("ix_offline_op_tenant_doc", "offline_operation", ["tenant_id", "doc_id"])
        op.create_index("ix_offline_op_tenant_status", "offline_operation", ["tenant_id", "status"])

    if "tenant_key" not in tables:
        op.create_table(
            "tenant_key",
            sa.Column(
                "tenant_id",
                sa.Integer,
                sa.ForeignKey("tenant.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column("version", sa.Integer(), primary_key=True),
            sa.Column("wrapped_key", sa.Text(), nullable=False),
            sa.Column("status", sa.String(16), nullable=False, server_default="active"),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "created_by",
                sa.Integer,
                sa.ForeignKey("user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "meta", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")
            ),
        )


def downgrade() -> None:
    tables = _tables()
    for table in ("tenant_key", "offline_operation", "offline_document", "offline_authz_pack"):
        if table in tables:
            op.drop_table(table)
