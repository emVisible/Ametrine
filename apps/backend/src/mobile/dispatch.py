"""移动端快速派发：受限选项投影与幂等创建入口。

设备令牌只走 `/api/mobile/*`；这里的端点不直接暴露桌面 `/api/pa/tasks` 的
context_refs/network/capability_profile/budget 等危险字段，由服务端固定或沿用项目默认。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.build.dsh import EngineSupervisor
from src.build.projects import list_projects
from src.models import BuildWorkspace, MobileDevice, PaTask, PluginAudit, User
from src.pa.delivery import list_presets
from src.pa.dto import TaskSpecIn
from src.pa.service import DEFAULT_TASK_ACCEPTANCE, PaTaskService
from src.personal.context import public_items
from src.personal.service import PersonalService

from . import views
from .auth import MobileContext
from .dto import MobileTaskCreateIn

# 滑动窗口限额：默认值可按模块常量调整（测试 monkeypatch 这些常量）。
DEVICE_WINDOW_SECONDS = 10 * 60
DEVICE_MAX_TASKS = 5
USER_WINDOW_SECONDS = 24 * 60 * 60
USER_MAX_TASKS = 30


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _dispatch_workspaces(
    db: AsyncSession, user: User
) -> list[BuildWorkspace]:
    """用户可派发的项目：顺序与默认解析一致，排除内部任务 worktree。"""
    return await list_projects(db, user)


async def memory_recall(
    db: AsyncSession, ctx: MobileContext, query: str, *, limit: int = 5
) -> dict[str, Any]:
    """Goal-scoped memory preview for Quick Dispatch (preview fields only)."""
    pack = await PersonalService(db).recall(
        ctx.user, query, limit=limit, companion_id=None
    )
    items = public_items(pack, limit=limit)
    return {"items": items, "count": len(items)}


def _memory_refs(event_ids: list[str]) -> list[dict[str, Any]]:
    return [
        {"type": "personal_quote", "event_id": event_id}
        for event_id in event_ids
    ]


async def get_dispatch_options(db: AsyncSession, user: User) -> dict[str, Any]:
    """GET /api/mobile/dispatch-options 的投影：只有安全 id/名称/会话摘要，不泄露本机路径。"""
    from src.models import BuildSession  # noqa: PLC0415
    from src.pa.service import PaTaskService  # noqa: PLC0415

    rows = await _dispatch_workspaces(db, user)
    task_service = PaTaskService(db)
    workspaces: list[dict[str, Any]] = []
    for row in rows:
        primary = await task_service.primary_session_for(row)
        sessions = (
            await db.execute(
                select(BuildSession)
                .where(
                    BuildSession.workspace_id == row.id,
                    BuildSession.user_id == user.id,
                    BuildSession.kind != "creator",
                    BuildSession.archived.is_(False),
                )
                .order_by(BuildSession.updated_at.desc(), BuildSession.created_at.desc())
                .limit(10)
            )
        ).scalars().all()
        workspaces.append(
            {
                "id": str(row.id),
                "name": row.name,
                "primary_session": (
                    {
                        "id": str(primary.id),
                        "title": primary.title,
                        "status": primary.status,
                        "updated_at": primary.updated_at.isoformat()
                        if primary.updated_at is not None
                        else None,
                    }
                    if primary is not None
                    else None
                ),
                "sessions": [
                    {
                        "id": str(item.id),
                        "title": item.title,
                        "status": item.status,
                        "updated_at": item.updated_at.isoformat()
                        if item.updated_at is not None
                        else None,
                    }
                    for item in sessions
                ],
            }
        )
    return {
        "workspaces": workspaces,
        "default_workspace_id": workspaces[0]["id"] if workspaces else None,
        "presets": list_presets(),
        "default_preset": "standard",
    }


async def _count_mobile_tasks(
    db: AsyncSession,
    user_id: int,
    since: datetime,
    *,
    device_id: str | None = None,
) -> int:
    stmt = select(func.count(PaTask.id)).where(
        PaTask.user_id == user_id,
        PaTask.origin["source"].astext == "mobile",
        PaTask.created_at >= since,
    )
    if device_id is not None:
        stmt = stmt.where(PaTask.origin["device_id"].astext == device_id)
    return int((await db.execute(stmt)).scalar_one() or 0)


async def _find_mobile_dispatch(
    db: AsyncSession, user_id: int, device_id: str, request_id: str
) -> PaTask | None:
    return (
        await db.execute(
            select(PaTask)
            .where(
                PaTask.user_id == user_id,
                PaTask.origin["source"].astext == "mobile",
                PaTask.origin["device_id"].astext == device_id,
                PaTask.origin["request_id"].astext == request_id,
            )
            .limit(1)
        )
    ).scalar_one_or_none()


async def create_mobile_task(
    db: AsyncSession,
    ctx: MobileContext,
    body: MobileTaskCreateIn,
    *,
    supervisor: EngineSupervisor | None = None,
) -> dict[str, Any]:
    """POST /api/mobile/tasks：创建设备令牌下的受限任务，返回移动投影。"""
    device_id = str(ctx.device.id)
    request_id = body.request_id

    # 锁住设备行串行化同一设备的并发提交；_create_task 首次 commit 时任务行
    # 已带 origin(request_id) 落库，后到的请求会命中幂等分支只返回同一任务。
    locked = (
        await db.execute(
            select(MobileDevice)
            .where(MobileDevice.id == ctx.device.id, MobileDevice.revoked_at.is_(None))
            .with_for_update()
        )
    ).scalar_one_or_none()
    if locked is None:
        raise HTTPException(status_code=401, detail="移动设备未授权或已撤销")

    service = PaTaskService(db)
    existing = await _find_mobile_dispatch(db, ctx.user.id, device_id, request_id)
    if existing is not None:
        detail = await service.get_task(ctx.user, str(existing.id))
        return views.project_task_detail(detail)

    now = _now()
    device_count = await _count_mobile_tasks(
        db,
        ctx.user.id,
        now - timedelta(seconds=DEVICE_WINDOW_SECONDS),
        device_id=device_id,
    )
    if device_count >= DEVICE_MAX_TASKS:
        raise HTTPException(
            status_code=429,
            detail=(
                f"派发过于频繁：每台设备 {DEVICE_WINDOW_SECONDS // 60} 分钟内"
                f"最多 {DEVICE_MAX_TASKS} 个任务，请稍后再试"
            ),
        )
    user_count = await _count_mobile_tasks(
        db,
        ctx.user.id,
        now - timedelta(seconds=USER_WINDOW_SECONDS),
    )
    if user_count >= USER_MAX_TASKS:
        raise HTTPException(
            status_code=429,
            detail=f"24 小时内派发已达上限（{USER_MAX_TASKS} 个任务），请稍后再试",
        )

    project_ref: dict[str, Any] = {}
    project_id = (body.project_id or "").strip()
    if project_id:
        project_ref["project_id"] = project_id
    else:
        rows = await _dispatch_workspaces(db, ctx.user)
        if rows:
            project_ref["project_id"] = str(rows[0].id)

    acceptance = [
        item.strip() for item in body.acceptance if item and item.strip()
    ]
    spec = TaskSpecIn(
        title=(body.title or "").strip() or None,
        goal=body.goal.strip(),
        acceptance=acceptance or list(DEFAULT_TASK_ACCEPTANCE),
        origin={
            "source": "mobile",
            "device_id": device_id,
            "request_id": request_id,
        },
        project_ref=project_ref,
        context_refs=_memory_refs(body.memory_event_ids),
        deliverable_preset=body.deliverable_preset,
        approval_policy=body.approval_policy,
        dispatch_mode=body.dispatch_mode,
        session_id=(body.session_id or "").strip() or None,
    )
    task = await service._create_task(
        ctx.user, spec, start=True, supervisor=supervisor
    )
    detail = await service.get_task(ctx.user, str(task.id))
    project_ref_out = detail.get("project_ref") or task.project_ref or {}
    contract = detail.get("deliverable_contract") or task.meta or {}
    db.add(
        PluginAudit(
            tenant_id=getattr(ctx.user, "tenant_id", None),
            user_id=ctx.user.id,
            profile="mobile-dispatch",
            action="task_dispatch",
            target=str(task.id)[:255],
            status="ok",
            detail={
                "device_id": device_id,
                "project_id": str(project_ref_out.get("project_id") or ""),
                "deliverable_preset": detail.get("deliverable_preset")
                or (contract.get("preset") if isinstance(contract, dict) else None),
                "approval_policy": detail.get("approval_policy")
                or body.approval_policy,
                "dispatch_mode": body.dispatch_mode,
                "goal_chars": len(spec.goal),
                "request_id": request_id,
                "memory_refs": len(body.memory_event_ids),
            },
        )
    )
    await db.commit()
    return views.project_task_detail(detail)
