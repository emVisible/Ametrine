"""A2A inbound request -> PA task handoff columns.

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b2c3d4e5f6a7"
down_revision: Union[str, Sequence[str], None] = "a1b2c3d4e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID = postgresql.UUID(as_uuid=True)


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def _columns(table: str):
    inspector = sa.inspect(op.get_bind())
    if table not in inspector.get_table_names():
        return set()
    return {col["name"] for col in inspector.get_columns(table)}


def upgrade() -> None:
    if "a2a_inbound_request" not in _tables():
        return
    cols = _columns("a2a_inbound_request")
    if "pa_task_id" not in cols:
        op.add_column(
            "a2a_inbound_request",
            sa.Column(
                "pa_task_id",
                UUID,
                sa.ForeignKey("pa_task.id", ondelete="SET NULL"),
                nullable=True,
            ),
        )
        op.create_index(
            "ix_a2a_inbound_request_pa_task_id",
            "a2a_inbound_request",
            ["pa_task_id"],
        )
    if "dispatched_by" not in cols:
        op.add_column(
            "a2a_inbound_request",
            sa.Column(
                "dispatched_by",
                sa.Integer,
                sa.ForeignKey("user.id", ondelete="SET NULL"),
                nullable=True,
            ),
        )
    if "dispatched_at" not in cols:
        op.add_column(
            "a2a_inbound_request",
            sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        )


def downgrade() -> None:
    if "a2a_inbound_request" not in _tables():
        return
    cols = _columns("a2a_inbound_request")
    if "dispatched_at" in cols:
        op.drop_column("a2a_inbound_request", "dispatched_at")
    if "dispatched_by" in cols:
        op.drop_column("a2a_inbound_request", "dispatched_by")
    if "pa_task_id" in cols:
        op.drop_index(
            "ix_a2a_inbound_request_pa_task_id",
            table_name="a2a_inbound_request",
        )
        op.drop_column("a2a_inbound_request", "pa_task_id")
