"""知识库文档版本/元数据与分块结构元数据字段。

Revision ID: b0c1d2e3f4a5
Revises: a9f0b1c2d3e4
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b0c1d2e3f4a5"
down_revision: Union[str, Sequence[str], None] = "a9f0b1c2d3e4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSON = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.add_column("document", sa.Column("doc_group_id", sa.String(64), nullable=True))
    op.add_column("document", sa.Column("version_label", sa.String(64), nullable=True))
    op.add_column(
        "document",
        sa.Column(
            "status",
            sa.String(16),
            nullable=False,
            server_default=sa.text("'active'"),
        ),
    )
    op.add_column("document", sa.Column("valid_from", sa.DateTime(timezone=True), nullable=True))
    op.add_column("document", sa.Column("valid_to", sa.DateTime(timezone=True), nullable=True))
    op.add_column("document", sa.Column("source_url", sa.String(1024), nullable=True))
    op.add_column("document", sa.Column("language", sa.String(16), nullable=True))
    op.add_column("document", sa.Column("domain", sa.String(64), nullable=True))
    op.add_column(
        "document",
        sa.Column(
            "tags",
            JSON,
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.add_column("document", sa.Column("normalized_hash", sa.String(64), nullable=True))
    op.add_column("document", sa.Column("superseded_by", sa.String(64), nullable=True))
    op.add_column("document", sa.Column("supersedes_id", sa.String(64), nullable=True))
    op.create_index("ix_document_doc_group_id", "document", ["doc_group_id"])
    op.create_index("ix_document_domain", "document", ["domain"])
    op.create_index("ix_document_normalized_hash", "document", ["normalized_hash"])

    op.add_column("document_chunk", sa.Column("section_path", sa.Text(), nullable=True))
    op.add_column("document_chunk", sa.Column("ordinal", sa.Integer(), nullable=True))
    op.add_column("document_chunk", sa.Column("page", sa.Integer(), nullable=True))
    op.add_column("document_chunk", sa.Column("content_hash", sa.String(64), nullable=True))
    op.create_index("ix_document_chunk_content_hash", "document_chunk", ["content_hash"])


def downgrade() -> None:
    op.drop_index("ix_document_chunk_content_hash", table_name="document_chunk")
    op.drop_column("document_chunk", "content_hash")
    op.drop_column("document_chunk", "page")
    op.drop_column("document_chunk", "ordinal")
    op.drop_column("document_chunk", "section_path")

    op.drop_index("ix_document_normalized_hash", table_name="document")
    op.drop_index("ix_document_domain", table_name="document")
    op.drop_index("ix_document_doc_group_id", table_name="document")
    op.drop_column("document", "supersedes_id")
    op.drop_column("document", "superseded_by")
    op.drop_column("document", "normalized_hash")
    op.drop_column("document", "tags")
    op.drop_column("document", "domain")
    op.drop_column("document", "language")
    op.drop_column("document", "source_url")
    op.drop_column("document", "valid_to")
    op.drop_column("document", "valid_from")
    op.drop_column("document", "status")
    op.drop_column("document", "version_label")
    op.drop_column("document", "doc_group_id")
