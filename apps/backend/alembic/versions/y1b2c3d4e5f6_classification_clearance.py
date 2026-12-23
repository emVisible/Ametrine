"""classification labels and member clearance (mandatory ABAC condition).

Revision ID: y1b2c3d4e5f6
Revises: x0a1b2c3d4e5
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "y1b2c3d4e5f6"
down_revision: Union[str, Sequence[str], None] = "x0a1b2c3d4e5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_LEVELS = "('public','internal','confidential','restricted')"
_CHECKS = (
    ("database", "ck_database_classification", "classification"),
    ("collection", "ck_collection_classification", "classification"),
    ("document", "ck_document_classification", "classification"),
    ("tenant_member", "ck_tenant_member_clearance", "clearance"),
)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    for table, _name, column in _CHECKS:
        if table not in tables:
            continue
        cols = {col["name"] for col in inspector.get_columns(table)}
        if column not in cols:
            op.add_column(
                table,
                sa.Column(
                    column,
                    sa.String(16),
                    nullable=False,
                    server_default="internal",
                ),
            )
    if "tenant_member" in tables and "tenant" in tables:
        # 个人租户唯一归属人拥有最高许可，避免迁移后把自己的库锁在 internal 之外。
        op.execute(
            """
            UPDATE tenant_member tm
            SET clearance = 'restricted'
            FROM tenant t
            WHERE t.id = tm.tenant_id
              AND t.mode = 'personal'
              AND tm.role = 'owner'
            """
        )
    for table, name, column in _CHECKS:
        if table not in tables:
            continue
        constraints = {
            c["name"] for c in inspector.get_check_constraints(table)
        }
        if name not in constraints:
            op.create_check_constraint(name, table, f"{column} IN {_LEVELS}")


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    for table, name, column in _CHECKS:
        if table not in tables:
            continue
        constraints = {
            c["name"] for c in inspector.get_check_constraints(table)
        }
        if name in constraints:
            op.drop_constraint(name, table, type_="check")
        cols = {col["name"] for col in inspector.get_columns(table)}
        if column in cols:
            op.drop_column(table, column)
