"""Personal charter structured delegation policy.

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e5f6a7b8c9d0"
down_revision: Union[str, Sequence[str], None] = "d4e5f6a7b8c9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSONB = postgresql.JSONB(astext_type=sa.Text())


def _columns(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if table not in inspector.get_table_names():
        return set()
    return {col["name"] for col in inspector.get_columns(table)}


def upgrade() -> None:
    if "personal_charter_version" in sa.inspect(op.get_bind()).get_table_names():
        if "policy" not in _columns("personal_charter_version"):
            op.add_column(
                "personal_charter_version",
                sa.Column(
                    "policy",
                    JSONB,
                    nullable=False,
                    server_default=sa.text("'{}'::jsonb"),
                ),
            )


def downgrade() -> None:
    if "personal_charter_version" in sa.inspect(op.get_bind()).get_table_names():
        if "policy" in _columns("personal_charter_version"):
            op.drop_column("personal_charter_version", "policy")
