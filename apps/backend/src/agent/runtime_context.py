"""Build runtime 与 Agent MCP 网关共用的当前用户上下文组装。"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from src.activity.service import ActivityService
from src.context_taint import (
    memory_refs_taint,
    merge_taint_summaries,
    summarize_taint,
)
from src.models import BuildSession, BuildWorkspace, User
from src.personal.service import PersonalService
from src.user.preferences import render_memory_preferences


async def build_runtime_context(
    db: AsyncSession,
    user: User | None,
    *,
    session_id: str | None = None,
    section: str = "all",
) -> dict[str, Any]:
    """与 /api/build/context 同口径的上下文读取；只读、按既有上限截断。"""
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="账号已停用")
    personal = await PersonalService(db).context_for(user, companion_id=None)
    activity_items = await ActivityService(db).list(user, limit=15)
    out: dict[str, Any] = {"user": user.name}
    taint_parts: list[dict[str, Any]] = []
    if section in ("all", "brief", "now"):
        memory_block, memory_meta = render_memory_preferences(user)
        context_text = personal.get("prompt") or ""
        if memory_block:
            remaining = max(0, 8000 - len(memory_block) - 2)
            context_text = (
                f"{context_text[:remaining].rstrip()}\n\n{memory_block}".strip()
                if context_text
                else memory_block
            )
        out["personal_context"] = context_text[:8000]
        out["personal_events"] = personal.get("event_ids") or []
        out["memory_preferences"] = memory_meta
        if context_text.strip():
            taint_parts.append(
                memory_refs_taint(personal.get("references") or [])
            )
    if section in ("all", "activity"):
        out["recent_activity"] = [
            {
                "kind": item["kind"],
                "summary": item["summary"],
                "at": item["occurred_at"],
            }
            for item in activity_items
        ]
    if section in ("all", "project"):
        try:
            from src.pa import project_context  # noqa: PLC0415

            session = (
                await db.get(BuildSession, UUID(str(session_id)))
                if session_id
                else None
            )
            workspace = (
                await db.get(BuildWorkspace, session.workspace_id)
                if session is not None
                else None
            )
            if (
                session is not None
                and workspace is not None
                and session.user_id == user.id
                and getattr(session, "kind", "build") != "creator"
            ):
                brief = await project_context.build_project_brief(
                    db, workspace.id, workspace=workspace
                )
                out["project_context"] = brief.get("text") or ""
                out["project_state"] = {
                    "workspace_id": str(workspace.id),
                    "name": workspace.name,
                    "revision": int(brief.get("revision") or 0),
                }
                from src.pa import understanding as pa_understanding  # noqa: PLC0415
                from src.pa.understanding_service import load_active_fresh_claims  # noqa: PLC0415

                understanding_items = await load_active_fresh_claims(
                    db, workspace, limit=8
                )
                out["project_understanding"] = [
                    pa_understanding.serialize_claim(row, freshness=info)
                    for row, info in understanding_items
                ]
                taint_parts.append(summarize_taint([("caution", False)]))
        except Exception as exc:  # noqa: BLE001 项目上下文失败不拖垮通用 context
            from src.middleware.logger import config_logger  # noqa: PLC0415

            config_logger.warning("build context project section failed: %s", exc)
    if session_id:
        out["session_id"] = session_id
    out["context_taint"] = merge_taint_summaries(*taint_parts)
    return out
