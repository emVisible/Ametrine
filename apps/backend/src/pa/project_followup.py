"""项目未决项/下一步跟进触发器：复用 PaTrigger 收件箱与用户确认派发。"""

from __future__ import annotations

import os
from typing import Any, Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import BuildWorkspace, PaProjectLog, PaTrigger

from . import project_state
from .dto import TaskSpecIn

FOLLOWUP_KIND = "project_followup"
MAX_PER_SCAN = 5


def followups_enabled() -> bool:
    raw = os.environ.get("AMETRINE_PA_FOLLOWUPS_ENABLED")
    if raw is None:
        return False
    return raw.strip().lower() not in ("0", "false", "no", "off", "")


def trigger_id_for(workspace_id: UUID | str, log_id: int) -> str:
    return f"project_followup:{workspace_id}:{int(log_id)}"


async def scan_project_followups(
    db: AsyncSession,
    workspace: BuildWorkspace,
    *,
    user_id: int,
    actor: str = "user",
) -> dict[str, Any]:
    logs = await project_state.load_logs(db, workspace.id)
    state = project_state.reduce_logs(workspace.id, logs)
    entries: list[dict[str, Any]] = []
    for kind, bucket in (("open_loop", "open_loops"), ("next_step", "next_steps")):
        for item in list(state.get(bucket) or []):
            text = str(item.get("text") or "").strip()
            log_id = item.get("log_id")
            if not text or log_id is None:
                continue
            entries.append({"kind": kind, "text": text, "log_id": int(log_id)})
    entries.sort(key=lambda item: item["log_id"], reverse=True)
    entries = entries[:MAX_PER_SCAN]
    created_ids: list[str] = []
    skipped = 0
    for entry in entries:
        trigger_id = trigger_id_for(workspace.id, entry["log_id"])
        existing = (
            await db.execute(select(PaTrigger.id).where(PaTrigger.id == trigger_id))
        ).scalar_one_or_none()
        if existing is not None:
            skipped += 1
            continue
        text = entry["text"]
        spec = TaskSpecIn(
            title=f"跟进：{text[:60]}",
            goal=text,
            acceptance=["完成项目跟进项并回报结果"],
            origin={
                "source": "project_followup",
                "project_id": str(workspace.id),
                "workspace_id": str(workspace.id),
                "log_id": int(entry["log_id"]),
                "entry_kind": entry["kind"],
            },
            project_ref={"project_id": str(workspace.id)},
            dispatch_mode="auto",
        ).model_dump()
        row = PaTrigger(
            id=trigger_id,
            source_id=None,
            user_id=int(user_id),
            kind=FOLLOWUP_KIND,
            title=f"跟进：{text[:80]}",
            text=text,
            actor=actor[:120],
            refs=[f"project_log:{entry['log_id']}"],
            meta={
                "project_id": str(workspace.id),
                "workspace_id": str(workspace.id),
                "log_id": int(entry["log_id"]),
                "entry_kind": entry["kind"],
                "decision": "would_create",
                "reason": "project_followup",
                "would_create_task": True,
                "proposed_spec": spec,
            },
            status="would_create",
        )
        db.add(row)
        try:
            await db.commit()
            created_ids.append(trigger_id)
        except IntegrityError:
            await db.rollback()
            skipped += 1
    return {
        "created": created_ids,
        "created_count": len(created_ids),
        "skipped": skipped,
        "scanned": len(entries),
    }


async def maybe_scan_session_followups(db: AsyncSession, session: Any) -> Optional[dict[str, Any]]:
    """env 开启时在 checkpoint 完成后顺带扫描；失败不阻塞主流程。"""
    if not followups_enabled():
        return None
    workspace = await db.get(BuildWorkspace, session.workspace_id)
    if workspace is None:
        return None
    return await scan_project_followups(
        db, workspace, user_id=int(session.user_id), actor="system"
    )
