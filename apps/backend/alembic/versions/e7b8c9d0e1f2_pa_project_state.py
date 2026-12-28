"""PA project state/log/jobs and session-scoped attention.

Revision ID: e7b8c9d0e1f2
Revises: d6a7b8c9d0e1
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e7b8c9d0e1f2"
down_revision: Union[str, Sequence[str], None] = "d6a7b8c9d0e1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _columns(table: str) -> set[str]:
    return {col["name"] for col in sa.inspect(op.get_bind()).get_columns(table)}


def _indexes(table: str) -> set[str]:
    return {idx["name"] for idx in sa.inspect(op.get_bind()).get_indexes(table)}


def _fks(table: str) -> set[str]:
    return {fk["name"] for fk in sa.inspect(op.get_bind()).get_foreign_keys(table)}


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    tables = _tables()

    if "pa_project_state" not in tables:
        op.create_table(
            "pa_project_state",
            sa.Column(
                "workspace_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("build_workspace.id", ondelete="CASCADE"),
                primary_key=True,
            ),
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
            sa.Column("revision", sa.Integer(), nullable=False, server_default=sa.text("1")),
            sa.Column(
                "state",
                postgresql.JSONB(),
                nullable=False,
                server_default=sa.text("'{}'::jsonb"),
            ),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.Column(
                "updated_by",
                sa.Integer(),
                sa.ForeignKey("user.id", ondelete="SET NULL"),
                nullable=True,
            ),
        )
        op.create_index("ix_pa_project_state_user_id", "pa_project_state", ["user_id"])
        op.create_index("ix_pa_project_state_tenant_id", "pa_project_state", ["tenant_id"])

    if "pa_project_log" not in tables:
        op.create_table(
            "pa_project_log",
            sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
            sa.Column(
                "workspace_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("build_workspace.id", ondelete="CASCADE"),
                nullable=False,
            ),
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
            sa.Column(
                "session_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("build_session.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "run_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("build_run.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "task_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("pa_task.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("kind", sa.String(32), nullable=False, server_default="checkpoint"),
            sa.Column("status", sa.String(16), nullable=False, server_default="applied"),
            sa.Column("summary", sa.Text(), nullable=True),
            sa.Column(
                "payload",
                postgresql.JSONB(),
                nullable=False,
                server_default=sa.text("'{}'::jsonb"),
            ),
            sa.Column(
                "source",
                postgresql.JSONB(),
                nullable=False,
                server_default=sa.text("'{}'::jsonb"),
            ),
            sa.Column("actor", sa.String(32), nullable=False, server_default="system"),
            sa.Column("target_log_id", sa.BigInteger(), nullable=True),
            sa.Column("dedupe_key", sa.String(255), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.UniqueConstraint(
                "workspace_id", "dedupe_key", name="uq_pa_project_log_workspace_dedupe"
            ),
        )
        for col in ("workspace_id", "user_id", "tenant_id", "session_id", "run_id", "task_id", "kind", "status", "target_log_id"):
            op.create_index(f"ix_pa_project_log_{col}", "pa_project_log", [col])
        op.create_index(
            "ix_pa_project_log_workspace_created",
            "pa_project_log",
            ["workspace_id", "created_at"],
        )

    if "pa_project_job" not in tables:
        op.create_table(
            "pa_project_job",
            sa.Column(
                "id",
                postgresql.UUID(as_uuid=True),
                primary_key=True,
                server_default=sa.text("gen_random_uuid()"),
            ),
            sa.Column(
                "workspace_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("build_workspace.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "session_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("build_session.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("kind", sa.String(32), nullable=False, server_default="checkpoint"),
            sa.Column("dedupe_key", sa.String(255), nullable=False),
            sa.Column(
                "payload",
                postgresql.JSONB(),
                nullable=False,
                server_default=sa.text("'{}'::jsonb"),
            ),
            sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("max_attempts", sa.Integer(), nullable=False, server_default=sa.text("3")),
            sa.Column("available_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.UniqueConstraint(
                "workspace_id", "dedupe_key", name="uq_pa_project_job_workspace_dedupe"
            ),
        )
        for col in ("workspace_id", "session_id", "user_id", "kind", "status"):
            op.create_index(f"ix_pa_project_job_{col}", "pa_project_job", [col])
        op.create_index(
            "ix_pa_project_job_status_available",
            "pa_project_job",
            ["status", "available_at"],
        )

    # pa_attention: task_id 可空 + workspace_id/session_id
    cols = _columns("pa_attention")
    if "task_id" in cols:
        nullable = next(
            (c["nullable"] for c in sa.inspect(bind).get_columns("pa_attention") if c["name"] == "task_id"),
            False,
        )
        if not nullable:
            op.alter_column(
                "pa_attention",
                "task_id",
                existing_type=postgresql.UUID(as_uuid=True),
                nullable=True,
            )
    if "workspace_id" not in cols:
        op.add_column(
            "pa_attention",
            sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=True),
        )
        op.create_index("ix_pa_attention_workspace_id", "pa_attention", ["workspace_id"])
        if "fk_pa_attention_workspace_id" not in _fks("pa_attention"):
            op.create_foreign_key(
                "fk_pa_attention_workspace_id",
                "pa_attention",
                "build_workspace",
                ["workspace_id"],
                ["id"],
                ondelete="CASCADE",
            )
    if "session_id" not in cols:
        op.add_column(
            "pa_attention",
            sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=True),
        )
        op.create_index("ix_pa_attention_session_id", "pa_attention", ["session_id"])
        if "fk_pa_attention_session_id" not in _fks("pa_attention"):
            op.create_foreign_key(
                "fk_pa_attention_session_id",
                "pa_attention",
                "build_session",
                ["session_id"],
                ["id"],
                ondelete="SET NULL",
            )

    # pa_task: workspace_id/session_id
    cols = _columns("pa_task")
    if "workspace_id" not in cols:
        op.add_column(
            "pa_task",
            sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=True),
        )
        op.create_index("ix_pa_task_workspace_id", "pa_task", ["workspace_id"])
        if "fk_pa_task_workspace_id" not in _fks("pa_task"):
            op.create_foreign_key(
                "fk_pa_task_workspace_id",
                "pa_task",
                "build_workspace",
                ["workspace_id"],
                ["id"],
                ondelete="SET NULL",
            )
    if "session_id" not in cols:
        op.add_column(
            "pa_task",
            sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=True),
        )
        op.create_index("ix_pa_task_session_id", "pa_task", ["session_id"])
        if "fk_pa_task_session_id" not in _fks("pa_task"):
            op.create_foreign_key(
                "fk_pa_task_session_id",
                "pa_task",
                "build_session",
                ["session_id"],
                ["id"],
                ondelete="SET NULL",
            )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for table in ("pa_project_job", "pa_project_log", "pa_project_state"):
            if table in _tables():
                op.drop_table(table)
        for table, cols in (
            ("pa_attention", ("workspace_id", "session_id")),
            ("pa_task", ("workspace_id", "session_id")),
        ):
            existing = _columns(table)
            for col in cols:
                if col in existing:
                    op.drop_column(table, col)
