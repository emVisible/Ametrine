"""knowledge base ACL inheritance fields, tenant acl_epoch, database tenant ownership.

Revision ID: r4a5b6c7d8e9
Revises: q3f4a5b6c7d8
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "r4a5b6c7d8e9"
down_revision: Union[str, Sequence[str], None] = "q3f4a5b6c7d8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None
JSONB = postgresql.JSONB(astext_type=sa.Text())


def _cols(inspector, table):
    return {c["name"] for c in inspector.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "tenant_id" not in _cols(inspector, "database"):
        op.add_column("database", sa.Column("tenant_id", sa.Integer(), nullable=True))
        op.create_foreign_key(
            "fk_database_tenant_id", "database", "tenant", ["tenant_id"], ["id"],
            ondelete="SET NULL",
        )
        op.create_index("ix_database_tenant_id", "database", ["tenant_id"])
    if "acl_epoch" not in _cols(inspector, "tenant"):
        op.add_column(
            "tenant",
            sa.Column("acl_epoch", sa.Integer(), nullable=False, server_default="0"),
        )
    for table in ("collection", "document", "document_chunk"):
        if "inherit_acl" not in _cols(inspector, table):
            op.add_column(
                table,
                sa.Column("inherit_acl", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            )
    if "acl_anchor" not in _cols(inspector, "document_chunk"):
        op.add_column(
            "document_chunk",
            sa.Column("acl_anchor", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        )
    # 旧 1:1 绑定回填到 database.tenant_id；之后允许一个租户多库。
    op.execute(
        """
        UPDATE database d
        SET tenant_id = t.id
        FROM tenant t
        WHERE t.database_id = d.id AND d.tenant_id IS NULL
        """
    )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "acl_anchor" in _cols(inspector, "document_chunk"):
        op.drop_column("document_chunk", "acl_anchor")
    for table in ("collection", "document", "document_chunk"):
        if "inherit_acl" in _cols(inspector, table):
            op.drop_column(table, "inherit_acl")
    if "acl_epoch" in _cols(inspector, "tenant"):
        op.drop_column("tenant", "acl_epoch")
    if "tenant_id" in _cols(inspector, "database"):
        indexes = {idx["name"] for idx in inspector.get_indexes("database")}
        if "ix_database_tenant_id" in indexes:
            op.drop_index("ix_database_tenant_id", table_name="database")
        fks = {fk["name"] for fk in inspector.get_foreign_keys("database")}
        if "fk_database_tenant_id" in fks:
            op.drop_constraint("fk_database_tenant_id", "database", type_="foreignkey")
        op.drop_column("database", "tenant_id")
