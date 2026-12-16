"""build artifact KB import link

Revision ID: c8f3d5e9a2b4
Revises: b7e2c4d8f1a3
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c8f3d5e9a2b4"
down_revision: Union[str, Sequence[str], None] = "b7e2c4d8f1a3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "artifact",
        sa.Column("kb_document_id", postgresql.UUID(as_uuid=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("artifact", "kb_document_id")
