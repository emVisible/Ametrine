"""同一集合/版本组只允许一个 active 文档。

Revision ID: d2e3f4a5b6c7
Revises: c1d2e3f4a5b6
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d2e3f4a5b6c7"
down_revision: Union[str, Sequence[str], None] = "c1d2e3f4a5b6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 旧文档 doc_group_id 为 NULL 不参与唯一约束；新治理文档同组 active 只能有一个。
    op.create_index(
        "uq_document_active_group",
        "document",
        ["collection_id", "doc_group_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active' AND doc_group_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_document_active_group", table_name="document")
