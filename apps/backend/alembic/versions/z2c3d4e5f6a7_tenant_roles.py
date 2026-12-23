"""custom tenant roles (capability bundles) and member assignment.

Revision ID: z2c3d4e5f6a7
Revises: y1b2c3d4e5f6
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "z2c3d4e5f6a7"
down_revision: Union[str, Sequence[str], None] = "y1b2c3d4e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "tenant_role" not in tables:
        op.create_table(
            "tenant_role",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "tenant_id",
                sa.Integer(),
                sa.ForeignKey("tenant.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("name", sa.String(64), nullable=False),
            sa.Column(
                "permissions",
                JSONB,
                nullable=False,
                server_default=sa.text("'[]'::jsonb"),
            ),
            sa.Column(
                "created_by",
                sa.Integer(),
                sa.ForeignKey("user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
            ),
            sa.UniqueConstraint("tenant_id", "name", name="uq_tenant_role_name"),
        )
        op.create_index("ix_tenant_role_id", "tenant_role", ["id"])
        op.create_index("ix_tenant_role_tenant_id", "tenant_role", ["tenant_id"])
    if "tenant_member" in tables:
        cols = {col["name"] for col in inspector.get_columns("tenant_member")}
        if "custom_role_id" not in cols:
            op.add_column(
                "tenant_member",
                sa.Column("custom_role_id", sa.Integer(), nullable=True),
            )
        fks = {fk["name"] for fk in inspector.get_foreign_keys("tenant_member")}
        if "fk_tenant_member_custom_role_id" not in fks:
            op.create_foreign_key(
                "fk_tenant_member_custom_role_id",
                "tenant_member",
                "tenant_role",
                ["custom_role_id"],
                ["id"],
                ondelete="SET NULL",
            )
        indexes = {idx["name"] for idx in inspector.get_indexes("tenant_member")}
        if "ix_tenant_member_custom_role_id" not in indexes:
            op.create_index(
                "ix_tenant_member_custom_role_id",
                "tenant_member",
                ["custom_role_id"],
            )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "tenant_member" in tables:
        indexes = {idx["name"] for idx in inspector.get_indexes("tenant_member")}
        if "ix_tenant_member_custom_role_id" in indexes:
            op.drop_index(
                "ix_tenant_member_custom_role_id", table_name="tenant_member"
            )
        fks = {fk["name"] for fk in inspector.get_foreign_keys("tenant_member")}
        if "fk_tenant_member_custom_role_id" in fks:
            op.drop_constraint(
                "fk_tenant_member_custom_role_id",
                "tenant_member",
                type_="foreignkey",
            )
        cols = {col["name"] for col in inspector.get_columns("tenant_member")}
        if "custom_role_id" in cols:
            op.drop_column("tenant_member", "custom_role_id")
    tables = set(sa.inspect(bind).get_table_names())
    if "tenant_role" in tables:
        op.drop_table("tenant_role")
