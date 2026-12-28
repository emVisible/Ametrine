"""PA 项目回顾：确定性 digest，可幂等 append 到项目日志。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import (
    BuildWorkspace,
    PaProjectLog,
    PaProjectState,
)

from . import project_state


def _iso(value: Any) -> Optional[str]:
    return value.isoformat() if value is not None and hasattr(value, "isoformat") else None


def _period_key(period: Optional[str], now: Optional[datetime] = None) -> Optional[str]:
    if not period:
        return None
    clean = str(period).strip()
    if not clean:
        return None
    if clean in ("daily", "day"):
        moment = now or datetime.now(timezone.utc)
        return f"daily:{moment.date().isoformat()}"
    if clean in ("weekly", "week"):
        moment = now or datetime.now(timezone.utc)
        year, week, _ = moment.isocalendar()
        return f"weekly:{year}-W{week:02d}"
    return clean[:80]


def build_digest(
    state: dict[str, Any],
    *,
    checkpoints: list[PaProjectLog],
    candidate_count: int,
) -> tuple[str, dict[str, Any]]:
    focus = str(state.get("focus") or "").strip()
    decisions = list(state.get("decisions") or [])
    constraints = list(state.get("constraints") or [])
    open_loops = list(state.get("open_loops") or [])
    next_steps = list(state.get("next_steps") or [])
    recent_changes = list(state.get("recent_changes") or [])
    parts: list[str] = []
    if focus:
        parts.append(f"焦点：{focus[:200]}")
    parts.append(
        f"已确认决策 {len(decisions)} 条、约束 {len(constraints)} 条、未决问题 {len(open_loops)} 条"
    )
    if open_loops:
        texts = [str(item.get("text") or "").strip()[:120] for item in open_loops[-3:]]
        parts.append("未决：" + "；".join(t for t in texts if t))
    if next_steps:
        texts = [str(item.get("text") or "").strip()[:120] for item in next_steps[-3:]]
        parts.append("下一步：" + "；".join(t for t in texts if t))
    if recent_changes:
        latest = str((recent_changes[-1] or {}).get("summary") or "").strip()[:180]
        if latest:
            parts.append(f"最近变化：{latest}")
    parts.append(f"最近检查点 {len(checkpoints)} 个、待确认候选 {candidate_count} 条")
    summary = "项目回顾：" + "；".join(parts) + "。"
    payload = {
        "focus": focus[:400],
        "counts": {
            "decisions": len(decisions),
            "constraints": len(constraints),
            "open_loops": len(open_loops),
            "next_steps": len(next_steps),
            "checkpoints": len(checkpoints),
            "candidates": int(candidate_count),
        },
        "open_loops": [str(item.get("text") or "")[:300] for item in open_loops[-6:]],
        "next_steps": [str(item.get("text") or "")[:300] for item in next_steps[-6:]],
        "recent_changes": [
            {
                "log_id": item.get("log_id"),
                "summary": str(item.get("summary") or "")[:300],
                "changed_files": list(item.get("changed_files") or [])[:8],
            }
            for item in recent_changes[-5:]
        ],
        "checkpoint_log_ids": [int(row.id) for row in checkpoints[-8:]],
    }
    return summary[:4000], payload


async def generate_project_review(
    db: AsyncSession,
    *,
    workspace: BuildWorkspace,
    user_id: int,
    period: Optional[str] = None,
    now: Optional[datetime] = None,
    actor: str = "user",
    updated_by: Optional[int] = None,
) -> tuple[PaProjectLog, Optional[PaProjectState], bool]:
    """生成项目回顾日志；带 period 时按周期幂等。返回 (log, state, created)。"""
    period_key = _period_key(period, now=now)
    dedupe_key = f"review:{period_key}" if period_key else None
    if dedupe_key:
        existing = (
            await db.execute(
                select(PaProjectLog).where(
                    PaProjectLog.workspace_id == workspace.id,
                    PaProjectLog.dedupe_key == dedupe_key,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            state_row = await db.get(PaProjectState, workspace.id)
            return existing, state_row, False
    logs = await project_state.load_logs(db, workspace.id)
    state = project_state.reduce_logs(workspace.id, logs)
    checkpoints = [row for row in logs if row.kind == "checkpoint"]
    candidates = await project_state.pending_candidates(db, workspace.id)
    summary, payload = build_digest(
        state, checkpoints=checkpoints, candidate_count=len(candidates)
    )
    row, state_row = await project_state.append_project_log(
        db,
        workspace_id=workspace.id,
        user_id=user_id,
        tenant_id=workspace.tenant_id,
        kind="project_review",
        status="applied",
        summary=summary,
        payload=payload,
        source={
            "workspace_id": str(workspace.id),
            "period": period_key,
            "checkpoint_log_ids": payload["checkpoint_log_ids"],
            "llm": False,
        },
        actor=actor,
        dedupe_key=dedupe_key,
        updated_by=updated_by if updated_by is not None else user_id,
    )
    return row, state_row, True
