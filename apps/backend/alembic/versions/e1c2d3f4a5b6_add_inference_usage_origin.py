"""add origin marker to inference_usage for build quota attribution

Revision ID: e1c2d3f4a5b6
Revises: f7a1c2d3e4b5
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e1c2d3f4a5b6"
down_revision: Union[str, Sequence[str], None] = "f7a1c2d3e4b5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "inference_usage",
        sa.Column(
            "origin",
            sa.String(length=16),
            nullable=False,
            server_default="chat",
        ),
    )
    op.execute(
        """
        UPDATE inference_usage i
        SET origin = 'build'
        WHERE i.role = 'llm'
          AND i.user_id IS NOT NULL
          AND EXISTS (
              SELECT 1
              FROM build_session s
              WHERE CAST(s.id AS text) = i.conversation_id
                AND s.user_id = i.user_id
          )
        """
    )


def downgrade() -> None:
    op.drop_column("inference_usage", "origin")
