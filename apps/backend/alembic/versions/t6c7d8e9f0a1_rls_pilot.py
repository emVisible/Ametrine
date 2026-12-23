"""RLS pilot: tenant isolation policies on build_workspace / authz_relation.

Revision ID: t6c7d8e9f0a1
Revises: s5b6c7d8e9f0
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "t6c7d8e9f0a1"
down_revision: Union[str, Sequence[str], None] = "s5b6c7d8e9f0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PILOT_TABLES = ("build_workspace", "authz_relation")


def _policy_sql(table: str) -> list[str]:
    return [
        f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY",
        f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY",
        f"DROP POLICY IF EXISTS tenant_isolation ON {table}",
        f"""
        CREATE POLICY tenant_isolation ON {table}
        FOR ALL
        USING (
            tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::int
            OR current_setting('app.bypass_tenant_rls', true) = 'on'
        )
        WITH CHECK (
            tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::int
            OR current_setting('app.bypass_tenant_rls', true) = 'on'
        )
        """,
    ]


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    for table in PILOT_TABLES:
        if table not in tables:
            continue
        for statement in _policy_sql(table):
            op.execute(statement)


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    for table in PILOT_TABLES:
        if table not in tables:
            continue
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
