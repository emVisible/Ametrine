"""tenant identity: personal_tenant_id + backfill tenant_member + role check.

Revision ID: p2e3f4a5b6c7
Revises: o1d2e3f4a5b6
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "p2e3f4a5b6c7"
down_revision: Union[str, Sequence[str], None] = "o1d2e3f4a5b6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    cols = {col["name"] for col in inspector.get_columns("user")}
    if "personal_tenant_id" not in cols:
        op.add_column(
            "user",
            sa.Column("personal_tenant_id", sa.Integer(), nullable=True),
        )
        op.create_foreign_key(
            "fk_user_personal_tenant_id",
            "user",
            "tenant",
            ["personal_tenant_id"],
            ["id"],
            ondelete="SET NULL",
        )
        op.create_index(
            "ix_user_personal_tenant_id", "user", ["personal_tenant_id"]
        )

    # 把已有租户归属回填为个人租户指针 + 统一 TenantMember。
    op.execute(
        """
        UPDATE "user" u
        SET personal_tenant_id = u.tenant_id
        FROM tenant t
        WHERE t.id = u.tenant_id
          AND t.mode = 'personal'
          AND u.personal_tenant_id IS NULL
        """
    )
    op.execute(
        """
        UPDATE tenant_member
        SET role = 'member'
        WHERE role IS NULL OR role NOT IN ('owner', 'admin', 'member')
        """
    )
    op.execute(
        """
        INSERT INTO tenant_member (tenant_id, user_id, role, created_at)
        SELECT u.tenant_id, u.id,
               CASE WHEN t.mode = 'personal' THEN 'owner' ELSE 'member' END,
               now()
        FROM "user" u
        JOIN tenant t ON t.id = u.tenant_id
        WHERE u.tenant_id IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM tenant_member tm
              WHERE tm.tenant_id = u.tenant_id AND tm.user_id = u.id
          )
        """
    )
    constraints = {c["name"] for c in inspector.get_check_constraints("tenant_member")}
    if "ck_tenant_member_role" not in constraints:
        op.create_check_constraint(
            "ck_tenant_member_role",
            "tenant_member",
            "role IN ('owner','admin','member')",
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    constraints = {c["name"] for c in inspector.get_check_constraints("tenant_member")}
    if "ck_tenant_member_role" in constraints:
        op.drop_constraint("ck_tenant_member_role", "tenant_member", type_="check")
    cols = {col["name"] for col in inspector.get_columns("user")}
    if "personal_tenant_id" in cols:
        indexes = {idx["name"] for idx in inspector.get_indexes("user")}
        if "ix_user_personal_tenant_id" in indexes:
            op.drop_index("ix_user_personal_tenant_id", table_name="user")
        fks = {fk["name"] for fk in inspector.get_foreign_keys("user")}
        if "fk_user_personal_tenant_id" in fks:
            op.drop_constraint(
                "fk_user_personal_tenant_id", "user", type_="foreignkey"
            )
        op.drop_column("user", "personal_tenant_id")
