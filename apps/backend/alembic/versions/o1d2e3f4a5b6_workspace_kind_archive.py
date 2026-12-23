"""build_workspace: explicit kind/parent worktree + archive + global path unique.

Revision ID: o1d2e3f4a5b6
Revises: n0c1d2e3f4a5
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "o1d2e3f4a5b6"
down_revision: Union[str, Sequence[str], None] = "n0c1d2e3f4a5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    cols = {col["name"] for col in inspector.get_columns("build_workspace")}
    if "kind" not in cols:
        op.add_column(
            "build_workspace",
            sa.Column("kind", sa.String(16), nullable=False, server_default="project"),
        )
    if "parent_workspace_id" not in cols:
        op.add_column(
            "build_workspace",
            sa.Column("parent_workspace_id", UUID, nullable=True),
        )
    if "archived_at" not in cols:
        op.add_column(
            "build_workspace",
            sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        )

    # 旧的每任务 worktree 只写在 meta["worktree_of"]，回填为显式列。
    op.execute(
        """
        UPDATE build_workspace
        SET kind = 'worktree',
            parent_workspace_id = CASE
                WHEN (meta->>'worktree_of') ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                THEN (meta->>'worktree_of')::uuid
                ELSE NULL
            END
        WHERE meta ? 'worktree_of' AND coalesce(meta->>'worktree_of', '') <> ''
        """
    )
    # 清理指向不存在父项目的悬挂引用，避免加外键失败。
    op.execute(
        """
        UPDATE build_workspace
        SET parent_workspace_id = NULL
        WHERE parent_workspace_id IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM build_workspace parent WHERE parent.id = build_workspace.parent_workspace_id
          )
        """
    )
    # root_path 统一回填，并为全库路径唯一做准备。
    op.execute(
        """
        UPDATE build_workspace
        SET root_path = path
        WHERE coalesce(root_path, '') = '' AND coalesce(path, '') <> ''
        """
    )
    dup = bind.execute(
        sa.text(
            "SELECT root_path, count(*) FROM build_workspace "
            "WHERE coalesce(root_path, '') <> '' GROUP BY root_path HAVING count(*) > 1 LIMIT 5"
        )
    ).all()
    if dup:
        sample = ", ".join(str(row[0]) for row in dup)
        raise RuntimeError(
            f"build_workspace 存在重复 root_path，无法创建唯一约束：{sample}"
        )
    fks = {fk["name"] for fk in inspector.get_foreign_keys("build_workspace")}
    if "fk_build_workspace_parent_workspace_id" not in fks:
        op.create_foreign_key(
            "fk_build_workspace_parent_workspace_id",
            "build_workspace",
            "build_workspace",
            ["parent_workspace_id"],
            ["id"],
            ondelete="SET NULL",
        )
    indexes = {idx["name"] for idx in inspector.get_indexes("build_workspace")}
    if "ix_build_workspace_parent_workspace_id" not in indexes:
        op.create_index(
            "ix_build_workspace_parent_workspace_id",
            "build_workspace",
            ["parent_workspace_id"],
        )
    if "ix_build_workspace_archived_at" not in indexes:
        op.create_index(
            "ix_build_workspace_archived_at", "build_workspace", ["archived_at"]
        )
    if "uq_build_workspace_root_path" not in indexes:
        op.create_index(
            "uq_build_workspace_root_path",
            "build_workspace",
            ["root_path"],
            unique=True,
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    indexes = {idx["name"] for idx in inspector.get_indexes("build_workspace")}
    for name in (
        "uq_build_workspace_root_path",
        "ix_build_workspace_archived_at",
        "ix_build_workspace_parent_workspace_id",
    ):
        if name in indexes:
            op.drop_index(name, table_name="build_workspace")
    fks = {fk["name"] for fk in inspector.get_foreign_keys("build_workspace")}
    if "fk_build_workspace_parent_workspace_id" in fks:
        op.drop_constraint(
            "fk_build_workspace_parent_workspace_id",
            "build_workspace",
            type_="foreignkey",
        )
    cols = {col["name"] for col in inspector.get_columns("build_workspace")}
    for name in ("archived_at", "parent_workspace_id", "kind"):
        if name in cols:
            op.drop_column("build_workspace", name)
