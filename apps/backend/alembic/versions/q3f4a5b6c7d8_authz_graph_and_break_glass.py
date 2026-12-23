"""authz relation graph, groups and break-glass requests.

Revision ID: q3f4a5b6c7d8
Revises: p2e3f4a5b6c7
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "q3f4a5b6c7d8"
down_revision: Union[str, Sequence[str], None] = "p2e3f4a5b6c7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "authz_group" not in tables:
        op.create_table(
            "authz_group",
            sa.Column("id", UUID, primary_key=True),
            sa.Column("tenant_id", sa.Integer(), nullable=False),
            sa.Column("name", sa.String(120), nullable=False),
            sa.Column("created_by", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenant.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["created_by"], ["user.id"], ondelete="SET NULL"),
            sa.UniqueConstraint("tenant_id", "name", name="uq_authz_group_name"),
        )
        op.create_index("ix_authz_group_tenant_id", "authz_group", ["tenant_id"])
    if "authz_group_member" not in tables:
        op.create_table(
            "authz_group_member",
            sa.Column("group_id", UUID, nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
            sa.ForeignKeyConstraint(["group_id"], ["authz_group.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("group_id", "user_id"),
        )
        op.create_index("ix_authz_group_member_user_id", "authz_group_member", ["user_id"])
    if "authz_relation" not in tables:
        op.create_table(
            "authz_relation",
            sa.Column("id", UUID, primary_key=True),
            sa.Column("tenant_id", sa.Integer(), nullable=False),
            sa.Column("resource_type", sa.String(32), nullable=False),
            sa.Column("resource_id", sa.String(128), nullable=False),
            sa.Column("relation", sa.String(16), nullable=False),
            sa.Column("subject_type", sa.String(16), nullable=False),
            sa.Column("subject_id", sa.String(128), nullable=False),
            sa.Column("condition", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_by", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenant.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["created_by"], ["user.id"], ondelete="SET NULL"),
            sa.UniqueConstraint(
                "tenant_id", "resource_type", "resource_id",
                "relation", "subject_type", "subject_id",
                name="uq_authz_relation_grant",
            ),
        )
        op.create_index("ix_authz_relation_tenant_id", "authz_relation", ["tenant_id"])
        op.create_index("ix_authz_relation_resource_type", "authz_relation", ["resource_type"])
        op.create_index("ix_authz_relation_resource_id", "authz_relation", ["resource_id"])
        op.create_index(
            "ix_authz_relation_lookup", "authz_relation",
            ["tenant_id", "resource_type", "resource_id"],
        )
    if "break_glass_request" not in tables:
        op.create_table(
            "break_glass_request",
            sa.Column("id", UUID, primary_key=True),
            sa.Column("tenant_id", sa.Integer(), nullable=False),
            sa.Column("operator_user_id", sa.Integer(), nullable=False),
            sa.Column("scope_type", sa.String(32), nullable=False, server_default="tenant"),
            sa.Column("scope_id", sa.String(128), nullable=True),
            sa.Column("reason", sa.String(1000), nullable=False),
            sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
            sa.Column("approved_by", sa.Integer(), nullable=True),
            sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("decision_note", sa.String(500), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
            sa.Column("meta", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenant.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["operator_user_id"], ["user.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["approved_by"], ["user.id"], ondelete="SET NULL"),
        )
        op.create_index("ix_break_glass_request_tenant_id", "break_glass_request", ["tenant_id"])
        op.create_index("ix_break_glass_request_operator_user_id", "break_glass_request", ["operator_user_id"])
        op.create_index("ix_break_glass_request_status", "break_glass_request", ["status"])
        op.create_index(
            "ix_break_glass_operator_tenant", "break_glass_request",
            ["operator_user_id", "tenant_id", "status"],
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    for name in ("break_glass_request", "authz_relation", "authz_group_member", "authz_group"):
        if name in tables:
            op.drop_table(name)
