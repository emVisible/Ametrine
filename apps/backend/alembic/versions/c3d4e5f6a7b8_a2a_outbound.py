"""A2A outbound targets and messages.

Revision ID: c3d4e5f6a7b8
Revises: b2c3d4e5f6a7
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c3d4e5f6a7b8"
down_revision: Union[str, Sequence[str], None] = "b2c3d4e5f6a7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB(astext_type=sa.Text())


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    tables = _tables()
    if "a2a_outbound_target" not in tables:
        op.create_table(
            "a2a_outbound_target",
            sa.Column("id", UUID, primary_key=True),
            sa.Column(
                "tenant_id",
                sa.Integer(),
                sa.ForeignKey("tenant.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "created_by",
                sa.Integer(),
                sa.ForeignKey("user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("name", sa.String(200), nullable=False, server_default=""),
            sa.Column("card_url", sa.String(1024), nullable=False),
            sa.Column("endpoint_url", sa.String(1024), nullable=False),
            sa.Column("card_sha256", sa.String(64), nullable=False),
            sa.Column("card_snapshot", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
            sa.Column("status", sa.String(16), nullable=False, server_default="active"),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.UniqueConstraint(
                "tenant_id", "card_url", name="uq_a2a_outbound_target_tenant_card"
            ),
        )
        op.create_index(
            "ix_a2a_outbound_target_tenant_id",
            "a2a_outbound_target",
            ["tenant_id"],
        )
        op.create_index(
            "ix_a2a_outbound_target_tenant_status",
            "a2a_outbound_target",
            ["tenant_id", "status"],
        )
    if "a2a_outbound_request" not in tables:
        op.create_table(
            "a2a_outbound_request",
            sa.Column("id", UUID, primary_key=True),
            sa.Column(
                "tenant_id",
                sa.Integer(),
                sa.ForeignKey("tenant.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "target_id",
                UUID,
                sa.ForeignKey("a2a_outbound_target.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "created_by",
                sa.Integer(),
                sa.ForeignKey("user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("client_message_id", sa.String(80), nullable=False),
            sa.Column("text", sa.Text(), nullable=False, server_default=""),
            sa.Column("status", sa.String(16), nullable=False, server_default="sent"),
            sa.Column("remote_task_id", sa.String(128), nullable=True),
            sa.Column("remote_state", sa.String(32), nullable=True),
            sa.Column("response_text", sa.Text(), nullable=False, server_default=""),
            sa.Column("error", sa.Text(), nullable=False, server_default=""),
            sa.Column(
                "untrusted", sa.Boolean(), nullable=False, server_default=sa.text("true")
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint(
                "target_id",
                "client_message_id",
                name="uq_a2a_outbound_request_target_msg",
            ),
        )
        op.create_index(
            "ix_a2a_outbound_request_tenant_id",
            "a2a_outbound_request",
            ["tenant_id"],
        )
        op.create_index(
            "ix_a2a_outbound_request_target_id",
            "a2a_outbound_request",
            ["target_id"],
        )
        op.create_index(
            "ix_a2a_outbound_request_tenant_created",
            "a2a_outbound_request",
            ["tenant_id", "created_at"],
        )


def downgrade() -> None:
    tables = _tables()
    if "a2a_outbound_request" in tables:
        for idx in (
            "ix_a2a_outbound_request_tenant_created",
            "ix_a2a_outbound_request_target_id",
            "ix_a2a_outbound_request_tenant_id",
        ):
            op.drop_index(idx, table_name="a2a_outbound_request")
        op.drop_table("a2a_outbound_request")
    if "a2a_outbound_target" in tables:
        for idx in (
            "ix_a2a_outbound_target_tenant_status",
            "ix_a2a_outbound_target_tenant_id",
        ):
            op.drop_index(idx, table_name="a2a_outbound_target")
        op.drop_table("a2a_outbound_target")
