"""Inference costs: model prices and monthly budget settings.

Revision ID: j6e7f8a9b0c1
Revises: i5d6e7f8a9b0
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "j6e7f8a9b0c1"
down_revision: Union[str, Sequence[str], None] = "i5d6e7f8a9b0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("inference_price"):
        op.create_table(
            "inference_price",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "provider_id",
                sa.Integer(),
                sa.ForeignKey("inference_provider.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("model", sa.String(160), nullable=False),
            sa.Column("input_price", sa.Float(), nullable=False, server_default="0"),
            sa.Column("output_price", sa.Float(), nullable=False, server_default="0"),
            sa.Column("cache_read_price", sa.Float(), nullable=True),
            sa.Column(
                "created_at", sa.DateTime(timezone=True), server_default=sa.func.now()
            ),
            sa.Column(
                "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()
            ),
            sa.UniqueConstraint(
                "provider_id", "model", name="uq_inference_price_provider_model"
            ),
        )
        op.create_index(
            "ix_inference_price_provider_id", "inference_price", ["provider_id"]
        )
    if inspector.has_table("inference_setting"):
        columns = {col["name"] for col in inspector.get_columns("inference_setting")}
        if "currency" not in columns:
            op.add_column(
                "inference_setting",
                sa.Column(
                    "currency",
                    sa.String(8),
                    nullable=False,
                    server_default="USD",
                ),
            )
        if "monthly_budget" not in columns:
            op.add_column(
                "inference_setting",
                sa.Column("monthly_budget", sa.Float(), nullable=True),
            )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("inference_price"):
        op.drop_table("inference_price")
    if inspector.has_table("inference_setting"):
        columns = {col["name"] for col in inspector.get_columns("inference_setting")}
        if "monthly_budget" in columns:
            op.drop_column("inference_setting", "monthly_budget")
        if "currency" in columns:
            op.drop_column("inference_setting", "currency")
