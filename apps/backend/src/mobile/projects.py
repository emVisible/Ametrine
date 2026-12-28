"""移动端项目/会话/检查点只读投影与主会话发消息。"""

from __future__ import annotations

from typing import Any, Optional
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.build import projects as build_projects
from src.models import (
    BuildSession,
    BuildWorkspace,
    PaProjectJob,
    PaProjectLog,
    PaProjectState,
    PaTask,
    PluginAudit,
)
from src.pa import project_state as pa_project_state
from src.pa.project_service import PaProjectService
from src.pa.service import PaTaskService

from .auth import MobileContext
from .dto import MobileProjectMessageIn


def _iso(value: Any) -> Optional[str]:
    return value.isoformat() if value is not None and hasattr(value, "isoformat") else None


def _entry_brief(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "log_id": item.get("log_id"),
        "text": str(item.get("text") or "")[:300],
        "created_at": item.get("created_at"),
    }


def _checkpoint_brief(row: PaProjectLog) -> dict[str, Any]:
    payload = row.payload if isinstance(row.payload, dict) else {}
    source = row.source if isinstance(row.source, dict) else {}
    return {
        "log_id": int(row.id),
        "session_id": str(row.session_id) if row.session_id else None,
        "summary": (row.summary or "")[:500],
        "changed_files": [
            str(path)[:200] for path in (payload.get("changed_files") or [])[:10]
        ],
        "to_seq": source.get("to_seq"),
        "created_at": _iso(row.created_at),
    }


def _session_brief(session: BuildSession) -> dict[str, Any]:
    return {
        "id": str(session.id),
        "title": session.title,
        "status": session.status,
        "updated_at": _iso(session.updated_at),
    }


async def list_projects(db: AsyncSession, ctx: MobileContext) -> dict[str, Any]:
    service = PaProjectService(db)
    listing = await service.list_projects(ctx.user)
    items: list[dict[str, Any]] = []
    for item in listing.get("items", []):
        ws_id = UUID(str(item["id"]))
        workspace = await db.get(BuildWorkspace, ws_id)
        if workspace is None:
            continue
        state_row = await db.get(PaProjectState, ws_id)
        state = state_row.state if state_row is not None else {}
        primary = await PaTaskService(db).primary_session_for(workspace)
        latest = item.get("latest_checkpoint") or None
        items.append(
            {
                "id": str(ws_id),
                "name": workspace.name,
                "focus": str(state.get("focus") or ""),
                "confirmed": {
                    "decisions": len(state.get("decisions") or []),
                    "constraints": len(state.get("constraints") or []),
                    "open_loops": len(state.get("open_loops") or []),
                    "next_steps": len(state.get("next_steps") or []),
                },
                "pending_candidates": int(
                    (item.get("state") or {}).get("pending_candidates") or 0
                ),
                "open_loops": [
                    _entry_brief(entry)
                    for entry in list(state.get("open_loops") or [])[-3:]
                ],
                "next_steps": [
                    _entry_brief(entry)
                    for entry in list(state.get("next_steps") or [])[-3:]
                ],
                "primary_session": _session_brief(primary) if primary else None,
                "latest_checkpoint": (
                    {
                        "log_id": latest.get("log_id"),
                        "session_id": latest.get("session_id"),
                        "summary": latest.get("summary") or "",
                        "created_at": latest.get("created_at"),
                    }
                    if latest
                    else None
                ),
                "updated_at": _iso(state_row.updated_at) if state_row else None,
            }
        )
    return {"items": items, "total": len(items)}


async def get_project(
    db: AsyncSession, ctx: MobileContext, workspace_id: str
) -> dict[str, Any]:
    service = PaProjectService(db)
    detail = await service.get_project(ctx.user, workspace_id)
    workspace = await service._workspace(ctx.user, workspace_id, permission="read")
    state_raw = (detail.get("state") or {}).get("state") or {}
    state = {
        "focus": str(state_raw.get("focus") or ""),
        "brief": str(state_raw.get("brief") or ""),
        "decisions": [
            _entry_brief(entry) for entry in list(state_raw.get("decisions") or [])[-10:]
        ],
        "constraints": [
            _entry_brief(entry) for entry in list(state_raw.get("constraints") or [])[-10:]
        ],
        "open_loops": [
            _entry_brief(entry) for entry in list(state_raw.get("open_loops") or [])[-10:]
        ],
        "next_steps": [
            _entry_brief(entry) for entry in list(state_raw.get("next_steps") or [])[-10:]
        ],
        "notes": [
            _entry_brief(entry) for entry in list(state_raw.get("notes") or [])[-10:]
        ],
    }
    candidates = [
        {
            "id": int(row["id"]),
            "kind": row.get("kind"),
            "summary": str(row.get("summary") or "")[:300],
            "actor": row.get("actor"),
            "created_at": row.get("created_at"),
        }
        for row in (detail.get("candidates") or [])
    ]
    sessions: list[dict[str, Any]] = []
    for session in detail.get("sessions") or []:
        if session.get("kind") == "creator" or session.get("archived"):
            continue
        brief = _session_brief(
            BuildSession(
                id=UUID(str(session["id"])),
                title=session.get("title") or "",
                status=session.get("status") or "idle",
                updated_at=None,
            )
        )
        brief["kind"] = session.get("kind") or "build"
        brief["updated_at"] = session.get("updated_at")
        brief["latest_checkpoint"] = session.get("latest_checkpoint")
        sessions.append(brief)
    tasks = [
        {
            "id": str(task.get("id")),
            "title": task.get("title") or "",
            "stage": task.get("stage") or "",
            "updated_at": task.get("updated_at"),
            "latest_report": (
                {
                    "state": (task.get("latest_report") or {}).get("state"),
                    "summary": str(
                        ((task.get("latest_report") or {}).get("summary") or "")
                    )[:240],
                }
                if task.get("latest_report")
                else None
            ),
        }
        for task in (detail.get("tasks") or [])[:20]
    ]
    reviews = [
        {
            "id": int(row["id"]),
            "summary": str(row.get("summary") or "")[:500],
            "created_at": row.get("created_at"),
        }
        for row in (detail.get("reviews") or [])[:5]
    ]
    primary_raw = detail.get("primary_session")
    primary_out = None
    if isinstance(primary_raw, dict):
        primary_out = {
            "id": str(primary_raw.get("id") or ""),
            "title": primary_raw.get("title") or "",
            "status": primary_raw.get("status") or "idle",
            "updated_at": primary_raw.get("updated_at"),
        }
    elif sessions:
        primary_out = {
            "id": sessions[0]["id"],
            "title": sessions[0]["title"],
            "status": sessions[0]["status"],
            "updated_at": sessions[0].get("updated_at"),
        }
    return {
        "project": {"id": str(workspace.id), "name": workspace.name},
        "primary_session": primary_out,
        "state": {
            "revision": int((detail.get("state") or {}).get("revision") or 0),
            "updated_at": (detail.get("state") or {}).get("updated_at"),
            **state,
        },
        "candidates": candidates,
        "sessions": sessions,
        "tasks": tasks,
        "reviews": reviews,
        "sync": detail.get("sync") or {
            "pending_jobs": 0,
            "running_jobs": 0,
            "latest_checkpoint_id": None,
            "last_checkpoint_at": None,
            "last_synced_at": None,
        },
    }


async def list_checkpoints(
    db: AsyncSession,
    ctx: MobileContext,
    workspace_id: str,
    session_id: str,
    *,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    service = PaProjectService(db)
    page = await service.list_session_checkpoints(
        ctx.user, workspace_id, session_id, limit=limit, offset=offset
    )
    items = []
    for row in page.get("items", []):
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        items.append(
            {
                "id": int(row["id"]),
                "session_id": row.get("session_id"),
                "summary": str(row.get("summary") or "")[:500],
                "changed_files": [
                    str(path)[:200]
                    for path in (payload.get("changed_files") or [])[:10]
                ],
                "created_at": row.get("created_at"),
            }
        )
    return {
        "items": items,
        "has_more": bool(page.get("has_more")),
        "limit": int(page.get("limit") or limit),
        "offset": int(page.get("offset") or offset),
    }


async def send_main_message(
    db: AsyncSession,
    ctx: MobileContext,
    workspace_id: str,
    body: MobileProjectMessageIn,
    *,
    supervisor: Any,
) -> dict[str, Any]:
    service = PaProjectService(db)
    result = await service.send_project_message(
        ctx.user,
        workspace_id,
        text=body.text,
        session_id=body.session_id,
        mode="queue",
        supervisor=supervisor,
    )
    db.add(
        PluginAudit(
            tenant_id=getattr(ctx.user, "tenant_id", None),
            user_id=ctx.user.id,
            profile="mobile-project",
            action="main_message",
            target=str(result.get("session_id") or "")[:255],
            status="ok",
            detail={
                "workspace_id": workspace_id,
                "session_id": result.get("session_id"),
                "run_id": result.get("run_id"),
                "queued": bool(result.get("queued")),
                "text_len": len((body.text or "").strip()),
                "device_id": str(ctx.device.id),
            },
        )
    )
    await db.commit()
    return {
        "session_id": result.get("session_id"),
        "run_id": result.get("run_id"),
        "queued": bool(result.get("queued")),
    }
