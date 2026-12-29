"""知识库异步入库任务与重复/冲突审阅候选表。

Revision ID: c1d2e3f4a5b6
Revises: b0c1d2e3f4a5
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c1d2e3f4a5b6"
down_revision: Union[str, Sequence[str], None] = "b0c1d2e3f4a5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None
JSON = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.create_table(
        "kb_ingest_job",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenant.id", ondelete="SET NULL"), nullable=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="SET NULL"), nullable=True),
        sa.Column("collection_id", sa.Integer(), sa.ForeignKey("collection.id", ondelete="CASCADE"), nullable=False),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("job_type", sa.String(24), nullable=False, server_default="upload"),
        sa.Column("filename", sa.String(255), nullable=True),
        sa.Column("source_path", sa.String(1024), nullable=True),
        sa.Column("payload", JSON, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("available_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("result", JSON, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    for name, cols in (
        ("ix_kb_ingest_job_tenant_id", ["tenant_id"]),
        ("ix_kb_ingest_job_user_id", ["user_id"]),
        ("ix_kb_ingest_job_collection_id", ["collection_id"]),
        ("ix_kb_ingest_job_document_id", ["document_id"]),
        ("ix_kb_ingest_job_status", ["status"]),
    ):
        op.create_index(name, "kb_ingest_job", cols)

    op.create_table(
        "kb_review_candidate",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenant.id", ondelete="SET NULL"), nullable=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="SET NULL"), nullable=True),
        sa.Column("collection_id", sa.Integer(), sa.ForeignKey("collection.id", ondelete="CASCADE"), nullable=False),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("matched_document_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("matched_chunk_id", sa.Integer(), nullable=True),
        sa.Column("kind", sa.String(32), nullable=False, server_default="near_duplicate"),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("detail", JSON, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    for name, cols in (
        ("ix_kb_review_candidate_tenant_id", ["tenant_id"]),
        ("ix_kb_review_candidate_user_id", ["user_id"]),
        ("ix_kb_review_candidate_collection_id", ["collection_id"]),
        ("ix_kb_review_candidate_document_id", ["document_id"]),
        ("ix_kb_review_candidate_matched_document_id", ["matched_document_id"]),
        ("ix_kb_review_candidate_status", ["status"]),
    ):
        op.create_index(name, "kb_review_candidate", cols)


def downgrade() -> None:
    op.drop_table("kb_review_candidate")
    op.drop_table("kb_ingest_job")
