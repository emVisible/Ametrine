"""P4 perf indexes for authorization/collection/chunk hot lookups.

Revision ID: a3d4e5f6a7b8
Revises: z2c3d4e5f6a7
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a3d4e5f6a7b8"
down_revision: Union[str, Sequence[str], None] = "z2c3d4e5f6a7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_INDEXES = (
    ("ix_tenant_member_user_id", "tenant_member", ["user_id"]),
    ("ix_collection_database_id", "collection", ["database_id"]),
    ("ix_document_chunk_doc_id", "document_chunk", ["doc_id"]),
    (
        "ix_authz_relation_subject",
        "authz_relation",
        ["tenant_id", "resource_type", "relation", "subject_type", "subject_id"],
    ),
)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    for name, table, columns in _INDEXES:
        if table not in tables:
            continue
        existing = {idx["name"] for idx in inspector.get_indexes(table)}
        if name not in existing:
            op.create_index(name, table, columns)


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    for name, table, _columns in reversed(_INDEXES):
        if table not in tables:
            continue
        existing = {idx["name"] for idx in inspector.get_indexes(table)}
        if name in existing:
            op.drop_index(name, table_name=table)
