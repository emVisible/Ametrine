"""Drop persisted User.tenant_id dual-track after backfilling memberships.

Revision ID: x0a1b2c3d4e5
Revises: w9f0a1b2c3d4
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "x0a1b2c3d4e5"
down_revision: Union[str, Sequence[str], None] = "w9f0a1b2c3d4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def _cols(table: str):
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    if "user" not in _tables() or "tenant_id" not in _cols("user"):
        return
    # 1) 旧 user.tenant_id 指向个人租户时，回填稳定的 personal_tenant_id 指针。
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
    # 2) 每个遗留 user.tenant_id 都补成真实 TenantMember 行（成员事实单一来源）。
    op.execute(
        """
        INSERT INTO tenant_member (tenant_id, user_id, role, created_at)
        SELECT u.tenant_id, u.id, 'member', now()
        FROM "user" u
        JOIN tenant t ON t.id = u.tenant_id
        WHERE u.tenant_id IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM tenant_member tm
              WHERE tm.tenant_id = u.tenant_id AND tm.user_id = u.id
          )
        """
    )
    # 3) 个人租户的唯一归属用户至少是 owner。
    op.execute(
        """
        UPDATE tenant_member tm
        SET role = 'owner'
        FROM "user" u
        JOIN tenant t ON t.id = u.tenant_id
        WHERE tm.tenant_id = u.tenant_id
          AND tm.user_id = u.id
          AND t.mode = 'personal'
          AND u.personal_tenant_id = t.id
        """
    )
    op.execute("DROP INDEX IF EXISTS ix_user_tenant_id")
    op.drop_column("user", "tenant_id")


def downgrade() -> None:
    if "user" not in _tables() or "tenant_id" in _cols("user"):
        return
    op.add_column("user", sa.Column("tenant_id", sa.Integer(), nullable=True))
    op.create_index("ix_user_tenant_id", "user", ["tenant_id"])
    op.create_foreign_key(
        "user_tenant_id_fkey", "user", "tenant", ["tenant_id"], ["id"]
    )
    op.execute(
        """
        UPDATE "user" u
        SET tenant_id = COALESCE(
            u.personal_tenant_id,
            (SELECT tm.tenant_id FROM tenant_member tm
             WHERE tm.user_id = u.id ORDER BY tm.id LIMIT 1)
        )
        """
    )
