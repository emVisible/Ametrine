"""E2EE device keys, key wraps and encrypted memory vault.

Revision ID: d4e5f6a7b8c9
Revises: c3d4e5f6a7b8
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d4e5f6a7b8c9"
down_revision: Union[str, Sequence[str], None] = "c3d4e5f6a7b8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB(astext_type=sa.Text())


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    op.execute("CREATE SEQUENCE IF NOT EXISTS e2ee_memory_item_seq")
    tables = _tables()
    if "e2ee_device_key" not in tables:
        op.create_table(
            "e2ee_device_key",
            sa.Column("id", UUID, primary_key=True),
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
            sa.Column("label", sa.String(120), nullable=False, server_default=""),
            sa.Column("algorithm", sa.String(32), nullable=False, server_default="ECDH-P256"),
            sa.Column("public_key_jwk", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
            sa.Column("status", sa.String(16), nullable=False, server_default="active"),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        )
        for name, cols in (
            ("ix_e2ee_device_key_tenant_id", ["tenant_id"]),
            ("ix_e2ee_device_key_user_id", ["user_id"]),
            ("ix_e2ee_device_key_tenant_user", ["tenant_id", "user_id"]),
        ):
            op.create_index(name, "e2ee_device_key", cols)
    if "e2ee_key_wrap" not in tables:
        op.create_table(
            "e2ee_key_wrap",
            sa.Column("id", UUID, primary_key=True),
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
            sa.Column(
                "device_key_id",
                UUID,
                sa.ForeignKey("e2ee_device_key.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("key_version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column(
                "algorithm",
                sa.String(64),
                nullable=False,
                server_default="ECDH-P256+HKDF-SHA256+A256GCM",
            ),
            sa.Column("wrapped_key", sa.Text(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.UniqueConstraint(
                "device_key_id", "key_version", name="uq_e2ee_key_wrap_device_version"
            ),
        )
        for name, cols in (
            ("ix_e2ee_key_wrap_tenant_id", ["tenant_id"]),
            ("ix_e2ee_key_wrap_user_id", ["user_id"]),
            ("ix_e2ee_key_wrap_device_key_id", ["device_key_id"]),
        ):
            op.create_index(name, "e2ee_key_wrap", cols)
    if "e2ee_memory_item" not in tables:
        op.create_table(
            "e2ee_memory_item",
            sa.Column("id", UUID, primary_key=True),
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
            sa.Column("item_id", sa.String(64), nullable=False),
            sa.Column(
                "seq",
                sa.BigInteger(),
                nullable=False,
                server_default=sa.text("nextval('e2ee_memory_item_seq')"),
                unique=True,
            ),
            sa.Column("key_version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("alg", sa.String(32), nullable=False, server_default="AES-256-GCM"),
            sa.Column("nonce", sa.String(128), nullable=False, server_default=""),
            sa.Column("ciphertext", sa.Text(), nullable=False, server_default=""),
            sa.Column("deleted", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.UniqueConstraint("tenant_id", "item_id", name="uq_e2ee_memory_item_tenant_item"),
        )
        for name, cols in (
            ("ix_e2ee_memory_item_tenant_id", ["tenant_id"]),
            ("ix_e2ee_memory_item_user_id", ["user_id"]),
            ("ix_e2ee_memory_item_seq", ["seq"]),
            ("ix_e2ee_memory_item_tenant_user_seq", ["tenant_id", "user_id", "seq"]),
        ):
            op.create_index(name, "e2ee_memory_item", cols)


def downgrade() -> None:
    tables = _tables()
    if "e2ee_memory_item" in tables:
        for idx in (
            "ix_e2ee_memory_item_tenant_user_seq",
            "ix_e2ee_memory_item_seq",
            "ix_e2ee_memory_item_user_id",
            "ix_e2ee_memory_item_tenant_id",
        ):
            op.drop_index(idx, table_name="e2ee_memory_item")
        op.drop_table("e2ee_memory_item")
    if "e2ee_key_wrap" in tables:
        for idx in (
            "ix_e2ee_key_wrap_device_key_id",
            "ix_e2ee_key_wrap_user_id",
            "ix_e2ee_key_wrap_tenant_id",
        ):
            op.drop_index(idx, table_name="e2ee_key_wrap")
        op.drop_table("e2ee_key_wrap")
    if "e2ee_device_key" in tables:
        for idx in (
            "ix_e2ee_device_key_tenant_user",
            "ix_e2ee_device_key_user_id",
            "ix_e2ee_device_key_tenant_id",
        ):
            op.drop_index(idx, table_name="e2ee_device_key")
        op.drop_table("e2ee_device_key")
    op.execute("DROP SEQUENCE IF EXISTS e2ee_memory_item_seq")
