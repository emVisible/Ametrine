"""add inference_provider / inference_usage, extend role binding

Revision ID: b3f7c2d9a1e4
Revises: c7e2a58f1b34
Create Date: 2026-12-14

远程 LLM 接入（M1）。全部幂等：lifespan 的 create_all 会先把新表建出来，
所以迁移再跑时必须容忍「表已存在 / 列已存在」。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "b3f7c2d9a1e4"
down_revision: Union[str, Sequence[str], None] = "c4f1a8d2e736"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(bind, table: str, column: str) -> bool:
    return any(c["name"] == column for c in sa.inspect(bind).get_columns(table))


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    insp = sa.inspect(bind)

    if not insp.has_table("inference_provider"):
        op.create_table(
            "inference_provider",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("name", sa.String(length=64), nullable=False, unique=True),
            sa.Column("kind", sa.String(length=32), nullable=False, server_default="openai_compatible"),
            sa.Column("base_url", sa.String(length=512), nullable=False, server_default=""),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("extra", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
            sa.Column("credential_ciphertext", sa.LargeBinary(), nullable=True),
            sa.Column("credential_nonce", sa.LargeBinary(), nullable=True),
            sa.Column("credential_hint", sa.String(length=32), nullable=False, server_default=""),
            sa.Column("credential_key_version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenant.id", ondelete="CASCADE"), nullable=True),
            sa.Column("created_by", sa.Integer(), sa.ForeignKey("user.id", ondelete="SET NULL"), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
        )

    if not insp.has_table("inference_usage"):
        op.create_table(
            "inference_usage",
            sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
            sa.Column("request_id", sa.String(length=64), nullable=False),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="SET NULL"), nullable=True),
            sa.Column("conversation_id", sa.String(length=64), nullable=True),
            sa.Column("role", sa.String(length=16), nullable=False),
            sa.Column("provider_id", sa.Integer(), sa.ForeignKey("inference_provider.id", ondelete="SET NULL"), nullable=True),
            sa.Column("provider_kind", sa.String(length=32), nullable=False, server_default=""),
            sa.Column("model", sa.String(length=160), nullable=False, server_default=""),
            sa.Column("input_tokens", sa.BigInteger(), nullable=True),
            sa.Column("output_tokens", sa.BigInteger(), nullable=True),
            sa.Column("cache_read_tokens", sa.BigInteger(), nullable=True),
            sa.Column("cache_write_tokens", sa.BigInteger(), nullable=True),
            sa.Column("reasoning_tokens", sa.BigInteger(), nullable=True),
            sa.Column("usage_source", sa.String(length=16), nullable=False, server_default="missing"),
            sa.Column("raw_usage", postgresql.JSONB(), nullable=True),
            sa.Column("latency_ms", sa.Integer(), nullable=True),
            sa.Column("status", sa.String(length=16), nullable=False, server_default="ok"),
            sa.Column("error_class", sa.String(length=64), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
        )
        op.create_index("ix_inference_usage_user_created", "inference_usage", ["user_id", "created_at"])
        op.create_index("ix_inference_usage_provider_created", "inference_usage", ["provider_id", "created_at"])

    if insp.has_table("inference_role_binding"):
        if not _has_column(bind, "inference_role_binding", "provider_id"):
            op.add_column(
                "inference_role_binding",
                sa.Column("provider_id", sa.Integer(), nullable=True),
            )
            op.create_foreign_key(
                "inference_role_binding_provider_id_fkey",
                "inference_role_binding",
                "inference_provider",
                ["provider_id"],
                ["id"],
                ondelete="RESTRICT",
            )
        if not _has_column(bind, "inference_role_binding", "params"):
            op.add_column(
                "inference_role_binding",
                sa.Column(
                    "params",
                    postgresql.JSONB(),
                    nullable=False,
                    server_default=sa.text("'{}'::jsonb"),
                ),
            )

        # 种子本地 Xinference provider，并把旧绑定指过去。
        from sqlalchemy import text as sql_text

        pid = bind.execute(
            sql_text("SELECT id FROM inference_provider WHERE kind = 'xinference' ORDER BY id LIMIT 1")
        ).scalar()
        if pid is None:
            pid = bind.execute(
                sql_text(
                    "INSERT INTO inference_provider (name, kind, base_url, enabled) "
                    "VALUES ('本地 Xinference', 'xinference', '', true) RETURNING id"
                )
            ).scalar()
        bind.execute(
            sql_text(
                "UPDATE inference_role_binding SET provider_id = :pid WHERE provider_id IS NULL"
            ),
            {"pid": pid},
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    insp = sa.inspect(bind)
    if insp.has_table("inference_role_binding"):
        if _has_column(bind, "inference_role_binding", "params"):
            op.drop_column("inference_role_binding", "params")
        if _has_column(bind, "inference_role_binding", "provider_id"):
            op.drop_constraint(
                "inference_role_binding_provider_id_fkey",
                "inference_role_binding",
                type_="foreignkey",
            )
            op.drop_column("inference_role_binding", "provider_id")
    if insp.has_table("inference_usage"):
        op.drop_table("inference_usage")
    if insp.has_table("inference_provider"):
        op.drop_table("inference_provider")
