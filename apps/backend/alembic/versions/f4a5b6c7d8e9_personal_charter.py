"""Personal Charter immutable versions.

Revision ID: f4a5b6c7d8e9
Revises: e3f4a5b6c7d8
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f4a5b6c7d8e9"
down_revision: Union[str, Sequence[str], None] = "e3f4a5b6c7d8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    bind = op.get_bind()
    if sa.inspect(bind).has_table("personal_charter_version"):
        return
    op.create_table(
        "personal_charter_version",
        sa.Column("id", UUID, primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Integer(),
            sa.ForeignKey("tenant.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("note", sa.String(200), nullable=False, server_default=""),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "created_by",
            sa.Integer(),
            sa.ForeignKey("user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "tenant_id", "revision", name="uq_personal_charter_tenant_revision"
        ),
    )
    op.create_index(
        "ix_personal_charter_version_tenant_id",
        "personal_charter_version",
        ["tenant_id"],
    )
    op.create_index(
        "uq_personal_charter_active_tenant",
        "personal_charter_version",
        ["tenant_id"],
        unique=True,
        postgresql_where=sa.text("is_active"),
    )


def downgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("personal_charter_version"):
        return
    op.drop_index(
        "uq_personal_charter_active_tenant", table_name="personal_charter_version"
    )
    op.drop_index(
        "ix_personal_charter_version_tenant_id",
        table_name="personal_charter_version",
    )
    op.drop_table("personal_charter_version")
