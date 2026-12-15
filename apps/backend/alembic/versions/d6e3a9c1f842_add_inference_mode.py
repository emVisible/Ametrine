"""add inference mode setting and per-mode role bindings

Revision ID: d6e3a9c1f842
Revises: b3f7c2d9a1e4
Create Date: 2026-12-14

本地优先：默认 local。切换模式只改 inference_setting，不改绑定数据；
inference_role_binding 主键改为 (role, mode)，两套绑定互不覆盖。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d6e3a9c1f842"
down_revision: Union[str, Sequence[str], None] = "b3f7c2d9a1e4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    insp = sa.inspect(bind)
    if not insp.has_table("inference_setting"):
        op.create_table(
            "inference_setting",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("mode", sa.String(length=16), nullable=False, server_default="local"),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
            sa.Column("updated_by", sa.Integer(), sa.ForeignKey("user.id", ondelete="SET NULL"), nullable=True),
        )
    from sqlalchemy import text as sql_text

    bind.execute(
        sql_text("INSERT INTO inference_setting (id, mode) VALUES (1, 'local') ON CONFLICT (id) DO NOTHING")
    )
    if insp.has_table("inference_role_binding"):
        cols = {c["name"] for c in insp.get_columns("inference_role_binding")}
        if "mode" not in cols:
            op.add_column(
                "inference_role_binding",
                sa.Column("mode", sa.String(length=16), nullable=False, server_default="local"),
            )
        pk = insp.get_pk_constraint("inference_role_binding") or {}
        pk_cols = list(pk.get("constrained_columns") or [])
        if pk_cols == ["role"]:
            op.drop_constraint("inference_role_binding_pkey", "inference_role_binding", type_="primary")
            op.create_primary_key("inference_role_binding_pkey", "inference_role_binding", ["role", "mode"])


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    insp = sa.inspect(bind)
    if insp.has_table("inference_role_binding"):
        from sqlalchemy import text as sql_text

        bind.execute(sql_text("DELETE FROM inference_role_binding WHERE mode <> 'local'"))
        pk = insp.get_pk_constraint("inference_role_binding") or {}
        pk_cols = list(pk.get("constrained_columns") or [])
        if pk_cols == ["role", "mode"]:
            op.drop_constraint("inference_role_binding_pkey", "inference_role_binding", type_="primary")
            op.create_primary_key("inference_role_binding_pkey", "inference_role_binding", ["role"])
        cols = {c["name"] for c in insp.get_columns("inference_role_binding")}
        if "mode" in cols:
            op.drop_column("inference_role_binding", "mode")
    if insp.has_table("inference_setting"):
        op.drop_table("inference_setting")
