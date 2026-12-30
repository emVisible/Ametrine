"""PA task templates: user-authored reusable dispatch templates.

Revision ID: e3f4a5b6c7d8
Revises: d2e3f4a5b6c7
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e3f4a5b6c7d8"
down_revision: Union[str, Sequence[str], None] = "d2e3f4a5b6c7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "pa_task_template" in inspector.get_table_names():
        return
    op.create_table(
        "pa_task_template",
        sa.Column("id", UUID, primary_key=True, nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenant.id", ondelete="CASCADE"), nullable=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("instructions", sa.Text(), nullable=False, server_default=""),
        sa.Column("acceptance", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("default_dispatch_mode", sa.String(24), nullable=False, server_default="auto"),
        sa.Column("deliverable_preset", sa.String(32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint("user_id", "name", name="uq_pa_task_template_user_name"),
    )
    op.create_index("ix_pa_task_template_user_id", "pa_task_template", ["user_id"])
    op.create_index("ix_pa_task_template_tenant_id", "pa_task_template", ["tenant_id"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "pa_task_template" not in inspector.get_table_names():
        return
    op.drop_index("ix_pa_task_template_tenant_id", table_name="pa_task_template")
    op.drop_index("ix_pa_task_template_user_id", table_name="pa_task_template")
    op.drop_table("pa_task_template")
