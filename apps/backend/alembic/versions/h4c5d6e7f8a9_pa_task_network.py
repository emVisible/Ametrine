"""PA TaskSpec optional network override.

Revision ID: h4c5d6e7f8a9
Revises: g3b4c5d6e7f8
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "h4c5d6e7f8a9"
down_revision: Union[str, Sequence[str], None] = "g3b4c5d6e7f8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSON = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.add_column("pa_task", sa.Column("network", JSON, nullable=True))


def downgrade() -> None:
    op.drop_column("pa_task", "network")
