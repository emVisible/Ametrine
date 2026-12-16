"""PA M1 core: task, events, inputs, reports, attention, evidence, notifications

Revision ID: d9e4f6a1b3c5
Revises: c8f3d5e9a2b4
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d9e4f6a1b3c5"
down_revision: Union[str, Sequence[str], None] = "c8f3d5e9a2b4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSON = postgresql.JSONB(astext_type=sa.Text())
UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "pa_task",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenant.id", ondelete="CASCADE"), nullable=True),
        sa.Column("title", sa.String(200), nullable=False, server_default="Task"),
        sa.Column("goal", sa.Text(), nullable=False, server_default=""),
        sa.Column("acceptance", JSON, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("origin", JSON, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("project_ref", JSON, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("context_refs", JSON, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("context_text", sa.Text(), nullable=True),
        sa.Column("capability_profile", sa.String(32), nullable=False, server_default="full"),
        sa.Column("model_binding", sa.String(32), nullable=False, server_default="build"),
        sa.Column("budget", JSON, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("approval_policy", sa.String(16), nullable=False, server_default="standard"),
        sa.Column("proactive", JSON, nullable=True),
        sa.Column("stage", sa.String(24), nullable=False, server_default="queued"),
        sa.Column("build_session_id", UUID, nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("meta", JSON, nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    op.create_index("ix_pa_task_user_id", "pa_task", ["user_id"])
    op.create_index("ix_pa_task_tenant_id", "pa_task", ["tenant_id"])
    op.create_index("ix_pa_task_stage", "pa_task", ["stage"])
    op.create_index("ix_pa_task_build_session_id", "pa_task", ["build_session_id"])

    op.create_table(
        "pa_task_event",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("task_id", UUID, sa.ForeignKey("pa_task.id", ondelete="CASCADE"), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("type", sa.String(64), nullable=False),
        sa.Column("payload", JSON, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint("task_id", "seq", name="uq_pa_task_event_task_seq"),
    )
    op.create_index("ix_pa_task_event_task_id", "pa_task_event", ["task_id"])
    op.create_index("ix_pa_task_event_type", "pa_task_event", ["type"])

    op.create_table(
        "pa_task_input",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("task_id", UUID, sa.ForeignKey("pa_task.id", ondelete="CASCADE"), nullable=False),
        sa.Column("request_id", sa.String(128), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False, server_default="message"),
        sa.Column("text", sa.Text(), nullable=False, server_default=""),
        sa.Column("attachments", JSON, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("context_refs", JSON, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("meta", JSON, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.UniqueConstraint("task_id", "request_id", name="uq_pa_task_input_request"),
    )
    op.create_index("ix_pa_task_input_task_id", "pa_task_input", ["task_id"])
    op.create_index("ix_pa_task_input_request_id", "pa_task_input", ["request_id"])
    op.create_index("ix_pa_task_input_status", "pa_task_input", ["status"])

    op.create_table(
        "pa_task_report",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("task_id", UUID, sa.ForeignKey("pa_task.id", ondelete="CASCADE"), nullable=False),
        sa.Column("run_id", UUID, nullable=True),
        sa.Column("state", sa.String(16), nullable=False, server_default="progress"),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("evidence", JSON, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("attention_id", UUID, nullable=True),
        sa.Column("usage", JSON, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("next_action", sa.Text(), nullable=True),
        sa.Column("source", sa.String(32), nullable=False, server_default="worker"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_pa_task_report_task_id", "pa_task_report", ["task_id"])
    op.create_index("ix_pa_task_report_run_id", "pa_task_report", ["run_id"])
    op.create_index("ix_pa_task_report_attention_id", "pa_task_report", ["attention_id"])

    op.create_table(
        "pa_attention",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("task_id", UUID, sa.ForeignKey("pa_task.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("human_action", sa.Text(), nullable=False, server_default=""),
        sa.Column("details", JSON, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("options", JSON, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("reply_to", sa.String(255), nullable=True),
        sa.Column("response", JSON, nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_pa_attention_task_id", "pa_attention", ["task_id"])
    op.create_index("ix_pa_attention_user_id", "pa_attention", ["user_id"])
    op.create_index("ix_pa_attention_kind", "pa_attention", ["kind"])
    op.create_index("ix_pa_attention_status", "pa_attention", ["status"])
    op.create_index("ix_pa_attention_reply_to", "pa_attention", ["reply_to"])

    op.create_table(
        "pa_evidence",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("task_id", UUID, sa.ForeignKey("pa_task.id", ondelete="CASCADE"), nullable=False),
        sa.Column("run_id", UUID, nullable=True),
        sa.Column("kind", sa.String(32), nullable=False, server_default="note"),
        sa.Column("ref", sa.String(1024), nullable=True),
        sa.Column("hash", sa.String(64), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("meta", JSON, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_pa_evidence_task_id", "pa_evidence", ["task_id"])
    op.create_index("ix_pa_evidence_run_id", "pa_evidence", ["run_id"])

    op.create_table(
        "pa_notification",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("task_id", UUID, nullable=True),
        sa.Column("attention_id", UUID, nullable=True),
        sa.Column("kind", sa.String(32), nullable=False, server_default="attention"),
        sa.Column("dedupe_key", sa.String(255), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("title", sa.String(200), nullable=False, server_default=""),
        sa.Column("body", sa.Text(), nullable=False, server_default=""),
        sa.Column("payload", JSON, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint("dedupe_key", name="uq_pa_notification_dedupe"),
    )
    op.create_index("ix_pa_notification_user_id", "pa_notification", ["user_id"])
    op.create_index("ix_pa_notification_task_id", "pa_notification", ["task_id"])
    op.create_index("ix_pa_notification_attention_id", "pa_notification", ["attention_id"])
    op.create_index("ix_pa_notification_status", "pa_notification", ["status"])
    op.create_index("ix_pa_notification_dedupe_key", "pa_notification", ["dedupe_key"])

    op.add_column("build_session", sa.Column("task_id", UUID, nullable=True))
    op.create_foreign_key(
        "fk_build_session_task_id", "build_session", "pa_task", ["task_id"], ["id"], ondelete="SET NULL"
    )
    op.create_index("ix_build_session_task_id", "build_session", ["task_id"])
    op.add_column("build_run", sa.Column("task_id", UUID, nullable=True))
    op.create_foreign_key(
        "fk_build_run_task_id", "build_run", "pa_task", ["task_id"], ["id"], ondelete="SET NULL"
    )
    op.create_index("ix_build_run_task_id", "build_run", ["task_id"])


def downgrade() -> None:
    op.drop_index("ix_build_run_task_id", table_name="build_run")
    op.drop_constraint("fk_build_run_task_id", "build_run", type_="foreignkey")
    op.drop_column("build_run", "task_id")
    op.drop_index("ix_build_session_task_id", table_name="build_session")
    op.drop_constraint("fk_build_session_task_id", "build_session", type_="foreignkey")
    op.drop_column("build_session", "task_id")
    for table in (
        "pa_notification",
        "pa_evidence",
        "pa_attention",
        "pa_task_report",
        "pa_task_input",
        "pa_task_event",
        "pa_task",
    ):
        op.drop_table(table)
