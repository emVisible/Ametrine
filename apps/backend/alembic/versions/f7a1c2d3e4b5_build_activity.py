"""activity spine and build engine tables

Revision ID: f7a1c2d3e4b5
Revises: d6e3a9c1f842
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f7a1c2d3e4b5"
down_revision: Union[str, Sequence[str], None] = "d6e3a9c1f842"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "activity_event",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.Integer(),
                  sa.ForeignKey("tenant.id", ondelete="CASCADE"), nullable=True),
        sa.Column("user_id", sa.Integer(),
                  sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("actor", sa.String(length=64), nullable=False,
                  server_default=""),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("conversation_id", sa.String(length=64), nullable=True),
        sa.Column("session_id", sa.String(length=64), nullable=True),
        sa.Column("ref_id", sa.String(length=64), nullable=True),
        sa.Column("payload", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("occurred_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_activity_event_kind", "activity_event", ["kind"])
    op.create_index("ix_activity_event_conversation_id", "activity_event",
                    ["conversation_id"])
    op.create_index("ix_activity_event_session_id", "activity_event",
                    ["session_id"])
    op.create_index("ix_activity_event_ref_id", "activity_event", ["ref_id"])
    op.create_index("ix_activity_event_user_time", "activity_event",
                    ["user_id", "occurred_at"])
    op.create_index("ix_activity_event_tenant_time", "activity_event",
                    ["tenant_id", "occurred_at"])
    op.create_index("ix_activity_event_session", "activity_event",
                    ["session_id", "occurred_at"])

    op.create_table(
        "build_workspace",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", sa.Integer(),
                  sa.ForeignKey("tenant.id", ondelete="CASCADE"), nullable=True),
        sa.Column("user_id", sa.Integer(),
                  sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False,
                  server_default="Build"),
        sa.Column("path", sa.String(length=1024), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False,
                  server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now()),
        sa.Column("meta", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
    )
    op.create_index("ix_build_workspace_user_id", "build_workspace", ["user_id"])
    op.create_index("ix_build_workspace_tenant_id", "build_workspace",
                    ["tenant_id"])

    op.create_table(
        "build_session",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("build_workspace.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("tenant_id", sa.Integer(),
                  sa.ForeignKey("tenant.id", ondelete="CASCADE"), nullable=True),
        sa.Column("user_id", sa.Integer(),
                  sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False,
                  server_default="Build session"),
        sa.Column("kind", sa.String(length=16), nullable=False,
                  server_default="build"),
        sa.Column("preset", sa.String(length=32), nullable=False,
                  server_default="standard"),
        sa.Column("status", sa.String(length=16), nullable=False,
                  server_default="idle"),
        sa.Column("model", sa.String(length=160), nullable=False,
                  server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now()),
        sa.Column("meta", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
    )
    op.create_index("ix_build_session_workspace_id", "build_session",
                    ["workspace_id"])
    op.create_index("ix_build_session_user_id", "build_session", ["user_id"])
    op.create_index("ix_build_session_tenant_id", "build_session", ["tenant_id"])

    op.create_table(
        "build_run",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("session_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("build_session.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False,
                  server_default="running"),
        sa.Column("started_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now()),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("usage", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("meta", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
    )
    op.create_index("ix_build_run_session_id", "build_run", ["session_id"])

    op.create_table(
        "build_event",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("session_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("build_session.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("build_run.id", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("type", sa.String(length=64), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now()),
        sa.UniqueConstraint("session_id", "seq", name="uq_build_event_session_seq"),
    )
    op.create_index("ix_build_event_session_id", "build_event", ["session_id"])
    op.create_index("ix_build_event_run_id", "build_event", ["run_id"])

    op.create_table(
        "build_interaction",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("session_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("build_session.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("build_run.id", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("request_id", sa.String(length=128), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("status", sa.String(length=16), nullable=False,
                  server_default="pending"),
        sa.Column("response", postgresql.JSONB(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now()),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("session_id", "request_id",
                            name="uq_build_interaction_request"),
    )
    op.create_index("ix_build_interaction_session_id", "build_interaction",
                    ["session_id"])
    op.create_index("ix_build_interaction_run_id", "build_interaction",
                    ["run_id"])
    op.create_index("ix_build_interaction_status", "build_interaction",
                    ["status"])

    op.create_table(
        "artifact",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("session_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("build_session.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("build_workspace.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("tenant_id", sa.Integer(),
                  sa.ForeignKey("tenant.id", ondelete="CASCADE"), nullable=True),
        sa.Column("user_id", sa.Integer(),
                  sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("path", sa.String(length=1024), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False,
                  server_default=""),
        sa.Column("kind", sa.String(length=32), nullable=False,
                  server_default="file"),
        sa.Column("size", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("sha256", sa.String(length=64), nullable=False,
                  server_default=""),
        sa.Column("meta", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now()),
        sa.UniqueConstraint("session_id", "path", name="uq_artifact_session_path"),
    )
    op.create_index("ix_artifact_session_id", "artifact", ["session_id"])
    op.create_index("ix_artifact_workspace_id", "artifact", ["workspace_id"])
    op.create_index("ix_artifact_user_id", "artifact", ["user_id"])

    op.create_table(
        "plugin_audit",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.Integer(),
                  sa.ForeignKey("tenant.id", ondelete="CASCADE"), nullable=True),
        sa.Column("user_id", sa.Integer(),
                  sa.ForeignKey("user.id", ondelete="SET NULL"), nullable=True),
        sa.Column("profile", sa.String(length=64), nullable=False,
                  server_default=""),
        sa.Column("action", sa.String(length=64), nullable=False,
                  server_default=""),
        sa.Column("target", sa.String(length=255), nullable=False,
                  server_default=""),
        sa.Column("status", sa.String(length=16), nullable=False,
                  server_default="ok"),
        sa.Column("detail", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now()),
    )
    op.create_index("ix_plugin_audit_user_id", "plugin_audit", ["user_id"])
    op.create_index("ix_plugin_audit_tenant_id", "plugin_audit", ["tenant_id"])

    op.create_table(
        "profile_snapshot",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("profile", sa.String(length=64), nullable=False),
        sa.Column("label", sa.String(length=120), nullable=False,
                  server_default=""),
        sa.Column("path", sa.String(length=1024), nullable=False),
        sa.Column("files", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_by", sa.Integer(),
                  sa.ForeignKey("user.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now()),
        sa.Column("meta", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
    )
    op.create_index("ix_profile_snapshot_profile", "profile_snapshot", ["profile"])


def downgrade() -> None:
    op.drop_table("profile_snapshot")
    op.drop_table("plugin_audit")
    op.drop_table("artifact")
    op.drop_table("build_interaction")
    op.drop_table("build_event")
    op.drop_table("build_run")
    op.drop_table("build_session")
    op.drop_table("build_workspace")
    op.drop_table("activity_event")
