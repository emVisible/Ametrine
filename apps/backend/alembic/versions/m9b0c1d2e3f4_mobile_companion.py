"""Mobile companion: paired devices, restricted inbox API and Web Push.

Revision ID: m9b0c1d2e3f4
Revises: l8a9b0c1d2e3
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "m9b0c1d2e3f4"
down_revision: Union[str, Sequence[str], None] = "l8a9b0c1d2e3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("mobile_device"):
        op.create_table(
            "mobile_device",
            sa.Column("id", UUID, primary_key=True),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("user.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("name", sa.String(80), nullable=False, server_default=""),
            sa.Column("token_hash", sa.String(64), nullable=False),
            sa.Column(
                "token_version", sa.Integer(), nullable=False, server_default="0"
            ),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
            ),
            sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index("ix_mobile_device_user_id", "mobile_device", ["user_id"])
        op.create_index(
            "ix_mobile_device_token_hash",
            "mobile_device",
            ["token_hash"],
            unique=True,
        )

    if not inspector.has_table("mobile_push_subscription"):
        op.create_table(
            "mobile_push_subscription",
            sa.Column("id", UUID, primary_key=True),
            sa.Column(
                "device_id",
                UUID,
                sa.ForeignKey("mobile_device.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("endpoint", sa.String(1024), nullable=False),
            sa.Column("p256dh", sa.String(255), nullable=False),
            sa.Column("auth", sa.String(255), nullable=False),
            sa.Column("locale", sa.String(8), nullable=False, server_default="zh-CN"),
            sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_error", sa.String(200), nullable=False, server_default=""),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
            ),
            sa.UniqueConstraint(
                "device_id", "endpoint", name="uq_mobile_push_device_endpoint"
            ),
        )
        op.create_index(
            "ix_mobile_push_subscription_device_id",
            "mobile_push_subscription",
            ["device_id"],
        )

    if not inspector.has_table("mobile_push_delivery"):
        op.create_table(
            "mobile_push_delivery",
            sa.Column("id", UUID, primary_key=True),
            sa.Column(
                "notification_id",
                UUID,
                sa.ForeignKey("pa_notification.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "device_id",
                UUID,
                sa.ForeignKey("mobile_device.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "subscription_id",
                UUID,
                sa.ForeignKey("mobile_push_subscription.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "status", sa.String(16), nullable=False, server_default="pending"
            ),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_error", sa.String(200), nullable=False, server_default=""),
            sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
            ),
            sa.UniqueConstraint(
                "notification_id",
                "subscription_id",
                name="uq_mobile_push_delivery_notification_sub",
            ),
        )
        op.create_index(
            "ix_mobile_push_delivery_notification_id",
            "mobile_push_delivery",
            ["notification_id"],
        )
        op.create_index(
            "ix_mobile_push_delivery_device_id",
            "mobile_push_delivery",
            ["device_id"],
        )
        op.create_index(
            "ix_mobile_push_delivery_subscription_id",
            "mobile_push_delivery",
            ["subscription_id"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("mobile_push_delivery"):
        op.drop_table("mobile_push_delivery")
    if inspector.has_table("mobile_push_subscription"):
        op.drop_table("mobile_push_subscription")
    if inspector.has_table("mobile_device"):
        op.drop_table("mobile_device")
