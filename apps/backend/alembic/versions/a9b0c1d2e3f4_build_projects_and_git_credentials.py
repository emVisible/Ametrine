"""build project roots/capabilities and encrypted git credentials

Revision ID: a9b0c1d2e3f4
Revises: e1c2d3f4a5b6
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a9b0c1d2e3f4"
down_revision: Union[str, Sequence[str], None] = "e1c2d3f4a5b6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "build_workspace",
        sa.Column("root_path", sa.String(length=1024), nullable=False, server_default=""),
    )
    op.add_column(
        "build_workspace",
        sa.Column("slug", sa.String(length=120), nullable=False, server_default=""),
    )
    op.add_column(
        "build_workspace",
        sa.Column(
            "capabilities",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    # 保留现有数据：旧工作区把 path 作为项目根，slug 由 id 派生。
    op.execute(
        """
        UPDATE build_workspace
        SET root_path = path,
            slug = 'legacy-' || left(CAST(id AS text), 8)
        WHERE root_path = '' OR slug = ''
        """
    )
    op.create_table(
        "build_git_credential",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=True),
        sa.Column("provider", sa.String(length=32), nullable=False, server_default="github"),
        sa.Column("host", sa.String(length=255), nullable=False),
        sa.Column("credential_ciphertext", sa.LargeBinary(), nullable=True),
        sa.Column("credential_nonce", sa.LargeBinary(), nullable=True),
        sa.Column("credential_hint", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("credential_key_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=True,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=True,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenant.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id", "provider", "host", name="uq_build_git_credential_host"
        ),
    )
    op.create_index(
        "ix_build_git_credential_user_id", "build_git_credential", ["user_id"]
    )
    op.create_index(
        "ix_build_git_credential_tenant_id", "build_git_credential", ["tenant_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_build_git_credential_tenant_id", table_name="build_git_credential")
    op.drop_index("ix_build_git_credential_user_id", table_name="build_git_credential")
    op.drop_table("build_git_credential")
    op.drop_column("build_workspace", "capabilities")
    op.drop_column("build_workspace", "slug")
    op.drop_column("build_workspace", "root_path")
