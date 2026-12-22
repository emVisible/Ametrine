"""Amy (Expo) native push tokens and generalized delivery targets.

Revision ID: n0c1d2e3f4a5
Revises: m9b0c1d2e3f4
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "n0c1d2e3f4a5"
down_revision: Union[str, Sequence[str], None] = "m9b0c1d2e3f4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("mobile_push_token"):
        op.create_table(
            "mobile_push_token",
            sa.Column("id", UUID, primary_key=True),
            sa.Column(
                "device_id",
                UUID,
                sa.ForeignKey("mobile_device.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "provider", sa.String(16), nullable=False, server_default="expo"
            ),
            sa.Column("token", sa.String(255), nullable=False),
            sa.Column("platform", sa.String(16), nullable=False, server_default=""),
            sa.Column(
                "locale", sa.String(8), nullable=False, server_default="zh-CN"
            ),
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
                "provider", "token", name="uq_mobile_push_token_provider_token"
            ),
        )
        op.create_index(
            "ix_mobile_push_token_device_id", "mobile_push_token", ["device_id"]
        )

    if inspector.has_table("mobile_push_delivery"):
        columns = {
            col["name"] for col in inspector.get_columns("mobile_push_delivery")
        }
        if "subscription_id" in columns:
            op.alter_column(
                "mobile_push_delivery",
                "subscription_id",
                existing_type=UUID,
                nullable=True,
            )
        if "token_id" not in columns:
            op.add_column(
                "mobile_push_delivery",
                sa.Column(
                    "token_id",
                    UUID,
                    sa.ForeignKey(
                        "mobile_push_token.id", ondelete="CASCADE"
                    ),
                    nullable=True,
                ),
            )
        indexes = {
            idx["name"] for idx in inspector.get_indexes("mobile_push_delivery")
        }
        if "ix_mobile_push_delivery_token_id" not in indexes:
            op.create_index(
                "ix_mobile_push_delivery_token_id",
                "mobile_push_delivery",
                ["token_id"],
            )
        if "uq_mobile_push_delivery_notification_token" not in indexes:
            op.create_index(
                "uq_mobile_push_delivery_notification_token",
                "mobile_push_delivery",
                ["notification_id", "token_id"],
                unique=True,
                postgresql_where=sa.text("token_id IS NOT NULL"),
            )
        constraints = {
            c["name"] for c in inspector.get_unique_constraints("mobile_push_delivery")
        } | {
            c["name"] for c in inspector.get_check_constraints("mobile_push_delivery")
        }
        if "ck_mobile_push_delivery_one_target" not in constraints:
            op.create_check_constraint(
                "ck_mobile_push_delivery_one_target",
                "mobile_push_delivery",
                "(subscription_id IS NOT NULL) <> (token_id IS NOT NULL)",
            )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("mobile_push_delivery"):
        columns = {
            col["name"] for col in inspector.get_columns("mobile_push_delivery")
        }
        constraints = {
            c["name"] for c in inspector.get_check_constraints("mobile_push_delivery")
        }
        if "ck_mobile_push_delivery_one_target" in constraints:
            op.drop_constraint(
                "ck_mobile_push_delivery_one_target",
                "mobile_push_delivery",
                type_="check",
            )
        indexes = {
            idx["name"] for idx in inspector.get_indexes("mobile_push_delivery")
        }
        if "uq_mobile_push_delivery_notification_token" in indexes:
            op.drop_index(
                "uq_mobile_push_delivery_notification_token",
                table_name="mobile_push_delivery",
            )
        if "ix_mobile_push_delivery_token_id" in indexes:
            op.drop_index(
                "ix_mobile_push_delivery_token_id",
                table_name="mobile_push_delivery",
            )
        if "token_id" in columns:
            op.drop_column("mobile_push_delivery", "token_id")
        if "subscription_id" in columns:
            op.alter_column(
                "mobile_push_delivery",
                "subscription_id",
                existing_type=UUID,
                nullable=False,
            )
    if inspector.has_table("mobile_push_token"):
        op.drop_table("mobile_push_token")
