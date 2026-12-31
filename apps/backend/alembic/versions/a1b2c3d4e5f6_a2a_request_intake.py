"""A2A inbound request intake inbox.

Revision ID: a1b2c3d4e5f6
Revises: f0a1b2c3d4e5
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a1b2c3d4e5f6"
down_revision: Union[str, Sequence[str], None] = "f0a1b2c3d4e5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID = postgresql.UUID(as_uuid=True)


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def _columns(table: str):
    inspector = sa.inspect(op.get_bind())
    if table not in inspector.get_table_names():
        return set()
    return {col["name"] for col in inspector.get_columns(table)}


def upgrade() -> None:
    if "a2a_agent_publication" in _tables():
        if "allow_requests" not in _columns("a2a_agent_publication"):
            op.add_column(
                "a2a_agent_publication",
                sa.Column(
                    "allow_requests",
                    sa.Boolean,
                    nullable=False,
                    server_default=sa.text("false"),
                ),
            )
    if "a2a_inbound_request" not in _tables():
        op.create_table(
            "a2a_inbound_request",
            sa.Column("id", UUID, primary_key=True),
            sa.Column(
                "tenant_id",
                sa.Integer,
                sa.ForeignKey("tenant.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "publication_id",
                UUID,
                sa.ForeignKey("a2a_agent_publication.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("public_id", sa.String(32), nullable=False),
            sa.Column("agent_id", sa.String(32), nullable=False),
            sa.Column("client_message_id", sa.String(160), nullable=True),
            sa.Column(
                "sender_label", sa.String(80), nullable=False, server_default=""
            ),
            sa.Column("text", sa.Text(), nullable=False, server_default=""),
            sa.Column(
                "status", sa.String(16), nullable=False, server_default="pending"
            ),
            sa.Column(
                "decision_note", sa.Text(), nullable=False, server_default=""
            ),
            sa.Column(
                "decided_by",
                sa.Integer,
                sa.ForeignKey("user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
            ),
            sa.Column(
                "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()
            ),
            sa.UniqueConstraint(
                "publication_id",
                "client_message_id",
                name="uq_a2a_inbound_request_publication_client_msg",
            ),
        )
        op.create_index(
            "ix_a2a_inbound_request_tenant_id",
            "a2a_inbound_request",
            ["tenant_id"],
        )
        op.create_index(
            "ix_a2a_inbound_request_publication_id",
            "a2a_inbound_request",
            ["publication_id"],
        )
        op.create_index(
            "ix_a2a_inbound_request_public_id",
            "a2a_inbound_request",
            ["public_id"],
        )
        op.create_index(
            "ix_a2a_inbound_request_tenant_status",
            "a2a_inbound_request",
            ["tenant_id", "status"],
        )
        op.create_index(
            "ix_a2a_inbound_request_publication_created",
            "a2a_inbound_request",
            ["publication_id", "created_at"],
        )


def downgrade() -> None:
    if "a2a_inbound_request" in _tables():
        op.drop_table("a2a_inbound_request")
    if "a2a_agent_publication" in _tables():
        if "allow_requests" in _columns("a2a_agent_publication"):
            op.drop_column("a2a_agent_publication", "allow_requests")
