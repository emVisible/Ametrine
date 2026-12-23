"""Canonical device registry + capability grant ledger + mobile device link.

Revision ID: u7d8e9f0a1b2
Revises: t6c7d8e9f0a1
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "u7d8e9f0a1b2"
down_revision: Union[str, Sequence[str], None] = "t6c7d8e9f0a1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB(astext_type=sa.Text())


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def _cols(table: str):
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    tables = _tables()
    if "device" not in tables:
        op.create_table(
            "device",
            sa.Column("id", UUID, primary_key=True),
            sa.Column(
                "user_id",
                sa.Integer,
                sa.ForeignKey("user.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("name", sa.String(120), nullable=False, server_default=""),
            sa.Column("kind", sa.String(24), nullable=False, server_default="desktop"),
            sa.Column("public_key", sa.Text(), nullable=True),
            sa.Column("key_version", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("status", sa.String(16), nullable=False, server_default="active"),
            sa.Column("trust_level", sa.String(16), nullable=False, server_default="trusted"),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "meta", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")
            ),
        )
        op.create_index("ix_device_user_id", "device", ["user_id"])
        op.create_index("ix_device_status", "device", ["status"])

    if "capability_grant" not in tables:
        op.create_table(
            "capability_grant",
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
                nullable=True,
            ),
            sa.Column(
                "device_id",
                UUID,
                sa.ForeignKey("device.id", ondelete="CASCADE"),
                nullable=True,
            ),
            sa.Column("workspace_id", UUID, nullable=True),
            sa.Column("session_id", sa.String(128), nullable=True),
            sa.Column("parent_jti", sa.String(64), nullable=True),
            sa.Column("audience", sa.String(128), nullable=False),
            sa.Column(
                "scopes", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")
            ),
            sa.Column(
                "act", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")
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
        op.create_index("ix_capability_grant_user_id", "capability_grant", ["user_id"])
        op.create_index("ix_capability_grant_tenant_id", "capability_grant", ["tenant_id"])
        op.create_index("ix_capability_grant_device_id", "capability_grant", ["device_id"])
        op.create_index("ix_capability_grant_session_id", "capability_grant", ["session_id"])
        op.create_index("ix_capability_grant_parent_jti", "capability_grant", ["parent_jti"])
        op.create_index(
            "ix_capability_grant_user_exp", "capability_grant", ["user_id", "expires_at"]
        )
        op.create_index(
            "ix_capability_grant_device", "capability_grant", ["device_id", "revoked_at"]
        )

    if "mobile_device" in tables:
        if "device_id" not in _cols("mobile_device"):
            op.add_column(
                "mobile_device",
                sa.Column("device_id", UUID, nullable=True),
            )
        # 旧配对设备回填到统一设备表，并关联 mobile_device.device_id。
        op.execute(
            """
            INSERT INTO device
                (id, user_id, name, kind, public_key, key_version, status,
                 trust_level, created_at, updated_at, last_seen_at, revoked_at, meta)
            SELECT md.id, md.user_id, md.name, 'mobile', NULL, 0,
                   CASE WHEN md.revoked_at IS NULL THEN 'active' ELSE 'revoked' END,
                   'trusted', COALESCE(md.created_at, now()),
                   COALESCE(md.created_at, now()), md.last_seen_at, md.revoked_at,
                   '{}'::jsonb
            FROM mobile_device md
            ON CONFLICT (id) DO NOTHING
            """
        )
        op.execute(
            "UPDATE mobile_device SET device_id = id WHERE device_id IS NULL"
        )
        inspector = sa.inspect(op.get_bind())
        fks = {fk["name"] for fk in inspector.get_foreign_keys("mobile_device")}
        if "fk_mobile_device_device_id" not in fks:
            op.create_foreign_key(
                "fk_mobile_device_device_id",
                "mobile_device",
                "device",
                ["device_id"],
                ["id"],
                ondelete="CASCADE",
            )
        uniques = {u["name"] for u in inspector.get_unique_constraints("mobile_device")}
        if "uq_mobile_device_device_id" not in uniques:
            op.create_unique_constraint(
                "uq_mobile_device_device_id", "mobile_device", ["device_id"]
            )
        indexes = {i["name"] for i in inspector.get_indexes("mobile_device")}
        if "ix_mobile_device_device_id" not in indexes:
            op.create_index("ix_mobile_device_device_id", "mobile_device", ["device_id"])


def downgrade() -> None:
    tables = _tables()
    if "mobile_device" in tables:
        inspector = sa.inspect(op.get_bind())
        indexes = {i["name"] for i in inspector.get_indexes("mobile_device")}
        if "ix_mobile_device_device_id" in indexes:
            op.drop_index("ix_mobile_device_device_id", table_name="mobile_device")
        try:
            op.drop_constraint(
                "uq_mobile_device_device_id", "mobile_device", type_="unique"
            )
        except Exception:  # noqa: BLE001
            pass
        try:
            op.drop_constraint(
                "fk_mobile_device_device_id", "mobile_device", type_="foreignkey"
            )
        except Exception:  # noqa: BLE001
            pass
        if "device_id" in _cols("mobile_device"):
            op.drop_column("mobile_device", "device_id")
    if "capability_grant" in tables:
        op.drop_table("capability_grant")
    if "device" in tables:
        op.drop_table("device")
