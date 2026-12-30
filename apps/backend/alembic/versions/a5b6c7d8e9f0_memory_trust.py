"""Memory source trust and taint flags.

Revision ID: a5b6c7d8e9f0
Revises: f4a5b6c7d8e9
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a5b6c7d8e9f0"
down_revision: Union[str, Sequence[str], None] = "f4a5b6c7d8e9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

EXTERNAL_KINDS = (
    "web",
    "url",
    "file",
    "tool",
    "connector",
    "external",
    "imported",
    "third_party",
)


def upgrade() -> None:
    bind = op.get_bind()
    columns = {col["name"] for col in sa.inspect(bind).get_columns("personal_memory_item")}
    if "trust_level" not in columns:
        op.add_column(
            "personal_memory_item",
            sa.Column(
                "trust_level",
                sa.String(16),
                nullable=False,
                server_default="caution",
            ),
        )
    if "tainted" not in columns:
        op.add_column(
            "personal_memory_item",
            sa.Column(
                "tainted",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("false"),
            ),
        )
    quoted = ", ".join(f"'{kind}'" for kind in EXTERNAL_KINDS)
    op.execute(
        "UPDATE personal_memory_item SET trust_level = 'trusted' "
        "WHERE origin IN ('user_stated', 'user_confirmed', 'corrected')"
    )
    op.execute(
        f"""
        UPDATE personal_memory_item
        SET trust_level = 'untrusted', tainted = true
        WHERE origin = 'imported' OR EXISTS (
            SELECT 1
            FROM jsonb_array_elements(COALESCE(evidence, '[]'::jsonb)) AS entry
            WHERE lower(COALESCE(entry->>'source_kind', entry->>'kind', '')) IN ({quoted})
        )
        """
    )


def downgrade() -> None:
    bind = op.get_bind()
    columns = {col["name"] for col in sa.inspect(bind).get_columns("personal_memory_item")}
    if "tainted" in columns:
        op.drop_column("personal_memory_item", "tainted")
    if "trust_level" in columns:
        op.drop_column("personal_memory_item", "trust_level")
