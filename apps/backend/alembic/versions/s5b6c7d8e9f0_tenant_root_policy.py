"""tenant.allowed_roots policy + backfill workspace tenant ownership.

Revision ID: s5b6c7d8e9f0
Revises: r4a5b6c7d8e9
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "s5b6c7d8e9f0"
down_revision: Union[str, Sequence[str], None] = "r4a5b6c7d8e9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSONB = postgresql.JSONB(astext_type=sa.Text())


def _cols(inspector, table):
    return {c["name"] for c in inspector.get_columns(table)}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "allowed_roots" not in _cols(inspector, "tenant"):
        op.add_column("tenant", sa.Column("allowed_roots", JSONB, nullable=True))
    if "tenant_id" in _cols(inspector, "build_workspace"):
        # 旧工作区补齐租户归属：取属主当前默认租户（仅补空值，不改已有归属）。
        op.execute(
            """
            UPDATE build_workspace w
            SET tenant_id = u.tenant_id
            FROM "user" u
            WHERE w.user_id = u.id
              AND w.tenant_id IS NULL
              AND u.tenant_id IS NOT NULL
            """
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "allowed_roots" in _cols(inspector, "tenant"):
        op.drop_column("tenant", "allowed_roots")
