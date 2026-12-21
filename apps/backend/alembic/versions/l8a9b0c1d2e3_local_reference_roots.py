"""Local reference roots (read-only user-authorized folders).

Revision ID: l8a9b0c1d2e3
Revises: k7f8a9b0c1d2
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "l8a9b0c1d2e3"
down_revision: Union[str, Sequence[str], None] = "k7f8a9b0c1d2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("local_reference_root"):
        op.create_table(
            "local_reference_root",
            sa.Column("id", UUID, primary_key=True),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("user.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "tenant_id",
                sa.Integer(),
                sa.ForeignKey("tenant.id", ondelete="CASCADE"),
                nullable=True,
            ),
            sa.Column("path", sa.String(1024), nullable=False),
            sa.Column("name", sa.String(200), nullable=False, server_default=""),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
            ),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index(
            "ix_local_reference_root_user_id",
            "local_reference_root",
            ["user_id"],
        )
        op.create_index(
            "ix_local_reference_root_tenant_id",
            "local_reference_root",
            ["tenant_id"],
        )
        op.create_index(
            "uq_local_reference_root_active",
            "local_reference_root",
            ["user_id", "path"],
            unique=True,
            postgresql_where=sa.text("revoked_at IS NULL"),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("local_reference_root"):
        op.drop_table("local_reference_root")
