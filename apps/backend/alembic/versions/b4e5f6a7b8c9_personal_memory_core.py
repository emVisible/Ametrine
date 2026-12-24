"""Personal Memory Core projection/job/feedback tables.

Revision ID: b4e5f6a7b8c9
Revises: a3d4e5f6a7b8
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b4e5f6a7b8c9"
down_revision: Union[str, Sequence[str], None] = "a3d4e5f6a7b8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    if "personal_memory_item" not in tables:
        op.create_table(
            "personal_memory_item",
            sa.Column("id", sa.String(40), primary_key=True),
            sa.Column(
                "tenant_id",
                sa.Integer(),
                sa.ForeignKey("tenant.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("space", sa.String(64), nullable=False, server_default="user_core"),
            sa.Column("memory_type", sa.String(24), nullable=False),
            sa.Column("status", sa.String(24), nullable=False, server_default="candidate"),
            sa.Column("review_status", sa.String(24), nullable=False, server_default="pending"),
            sa.Column("origin", sa.String(24), nullable=False, server_default="inferred"),
            sa.Column("title", sa.String(200), nullable=False, server_default=""),
            sa.Column("text", sa.Text(), nullable=False),
            sa.Column("summary", sa.String(500), nullable=False, server_default=""),
            sa.Column("entity_key", sa.String(120), nullable=True),
            sa.Column(
                "evidence",
                postgresql.JSONB(),
                nullable=False,
                server_default=sa.text("'[]'::jsonb"),
            ),
            sa.Column("valid_from", sa.DateTime(timezone=True), nullable=True),
            sa.Column("valid_until", sa.DateTime(timezone=True), nullable=True),
            sa.Column("observed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("confidence", sa.Float(), nullable=False, server_default="0.5"),
            sa.Column("importance", sa.Float(), nullable=False, server_default="0.5"),
            sa.Column("decay_class", sa.String(24), nullable=False, server_default="fact"),
            sa.Column("use_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("cited_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("pinned", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("certified", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("certified_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("supersedes_id", sa.String(40), nullable=True),
            sa.Column("superseded_by_id", sa.String(40), nullable=True),
            sa.Column("conflict_group", sa.String(40), nullable=True),
            sa.Column("conflict_note", sa.Text(), nullable=True),
            sa.Column("due_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("review_due_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("auto_accept_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("content_hash", sa.String(64), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
            ),
            sa.Column(
                "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
            ),
        )
        op.create_index(
            "ix_personal_memory_item_tenant_id", "personal_memory_item", ["tenant_id"]
        )
        op.create_index("ix_personal_memory_item_status", "personal_memory_item", ["status"])
        op.create_index("ix_personal_memory_item_entity_key", "personal_memory_item", ["entity_key"])
        op.create_index(
            "ix_personal_memory_item_supersedes_id", "personal_memory_item", ["supersedes_id"]
        )
        op.create_index(
            "ix_personal_memory_item_superseded_by_id", "personal_memory_item", ["superseded_by_id"]
        )
        op.create_index(
            "ix_personal_memory_item_conflict_group", "personal_memory_item", ["conflict_group"]
        )
        op.create_index(
            "ix_personal_memory_item_scope",
            "personal_memory_item",
            ["tenant_id", "status", "space", "memory_type"],
        )
        op.create_index(
            "ix_personal_memory_item_used",
            "personal_memory_item",
            ["tenant_id", "last_used_at"],
        )
        op.create_index(
            "ix_personal_memory_item_text_trgm",
            "personal_memory_item",
            ["text"],
            postgresql_using="gin",
            postgresql_ops={"text": "gin_trgm_ops"},
        )

    if "personal_memory_job" not in tables:
        op.create_table(
            "personal_memory_job",
            sa.Column("id", sa.String(40), primary_key=True),
            sa.Column(
                "tenant_id",
                sa.Integer(),
                sa.ForeignKey("tenant.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("user.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("job_type", sa.String(32), nullable=False),
            sa.Column("source_kind", sa.String(32), nullable=False, server_default=""),
            sa.Column("source_id", sa.String(160), nullable=False, server_default=""),
            sa.Column("dedupe_key", sa.String(255), nullable=False),
            sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
            sa.Column(
                "run_after",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
            sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column(
                "payload",
                postgresql.JSONB(),
                nullable=False,
                server_default=sa.text("'{}'::jsonb"),
            ),
            sa.Column(
                "result_summary",
                postgresql.JSONB(),
                nullable=False,
                server_default=sa.text("'{}'::jsonb"),
            ),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
            ),
            sa.Column(
                "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
            ),
            sa.UniqueConstraint("dedupe_key", name="uq_personal_memory_job_dedupe"),
        )
        op.create_index(
            "ix_personal_memory_job_tenant_id", "personal_memory_job", ["tenant_id"]
        )
        op.create_index(
            "ix_personal_memory_job_user_id", "personal_memory_job", ["user_id"]
        )
        op.create_index(
            "ix_personal_memory_job_dedupe_key", "personal_memory_job", ["dedupe_key"]
        )
        op.create_index("ix_personal_memory_job_status", "personal_memory_job", ["status"])
        op.create_index(
            "ix_personal_memory_job_due", "personal_memory_job", ["status", "run_after"]
        )
        op.create_index(
            "ix_personal_memory_job_user_due",
            "personal_memory_job",
            ["user_id", "status", "run_after"],
        )

    if "personal_memory_feedback" not in tables:
        op.create_table(
            "personal_memory_feedback",
            sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
            sa.Column(
                "tenant_id",
                sa.Integer(),
                sa.ForeignKey("tenant.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("user.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "item_id",
                sa.String(40),
                sa.ForeignKey("personal_memory_item.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("signal", sa.String(16), nullable=False),
            sa.Column("source_kind", sa.String(24), nullable=False, server_default=""),
            sa.Column("source_id", sa.String(160), nullable=False, server_default=""),
            sa.Column("note", sa.String(500), nullable=False, server_default=""),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
            ),
        )
        op.create_index(
            "ix_personal_memory_feedback_tenant_id", "personal_memory_feedback", ["tenant_id"]
        )
        op.create_index(
            "ix_personal_memory_feedback_user_id", "personal_memory_feedback", ["user_id"]
        )
        op.create_index(
            "ix_personal_memory_feedback_item_id", "personal_memory_feedback", ["item_id"]
        )
        op.create_index(
            "ix_personal_memory_feedback_item",
            "personal_memory_feedback",
            ["tenant_id", "item_id", "created_at"],
        )


def downgrade() -> None:
    op.drop_table("personal_memory_feedback")
    op.drop_table("personal_memory_job")
    op.drop_table("personal_memory_item")
