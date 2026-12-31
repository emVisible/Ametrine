"""Memory Core API under /api/personal/memory/*."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.client import get_relation_db
from src.middleware.tags import ControllerTag
from src.models import PersonalMemoryJob, User
from src.user.auth.service import get_current_user
from src.user.preferences import (
    MemoryPreferences,
    normalize_memory_preferences,
    normalize_memory_preferences_for_response,
)

from . import pipeline
from .maintenance import memory_health, public_job_summary, rollback_maintenance
from .memory_dto import (
    CandidateAcceptIn,
    CommandIn,
    CompanionCreateIn,
    CompanionUpdateIn,
    ConflictResolveIn,
    FeedbackIn,
    ItemUpdateIn,
    MemoryEraseIn,
    MemoryImportIn,
    MemorySettingsIn,
    RememberIn,
)
from .companions import (
    COMPANION_COLORS,
    create_companion,
    get_companion,
    list_companions,
    normalize_companion_id,
    serialize_companion,
    update_companion,
)
from .erase import erase_memory_item
from .projection import MemoryProjection, item_to_dict
from .retrieval import digest_for_user, public_items, recall_for_user
from .sync import DEFAULT_SYNC_LIMIT, MAX_SYNC_LIMIT, MemorySyncService
from .worker import enqueue_manual_maintain

route_memory = APIRouter(
    prefix="/personal/memory",
    tags=[ControllerTag.personal],
    dependencies=[Depends(get_current_user)],
)


def _job_dict(job: PersonalMemoryJob) -> dict[str, Any]:
    return {
        "id": job.id,
        "job_type": job.job_type,
        "source_kind": job.source_kind,
        "source_id": job.source_id,
        "status": job.status,
        "attempts": job.attempts,
        "run_after": job.run_after.isoformat() if job.run_after else None,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "last_error": job.last_error,
        "result_summary": public_job_summary(job.result_summary),
    }


async def _tenant(db: AsyncSession, user: User) -> int:
    projection = MemoryProjection(db)
    return await projection.tenant_for_user(user)


@route_memory.get("/digest", summary="[Memory] 小份常驻关系/核心 digest 预览")
async def get_memory_digest(
    companion: Optional[str] = Query("amy", max_length=32),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    cid = normalize_companion_id(companion)
    return await digest_for_user(db, current_user, companion_id=cid)


@route_memory.get("/sync", summary="[Memory] 增量同步个人记忆（游标/变更/删除，异常自动全量重拉）")
async def sync_memory(
    cursor: Optional[str] = Query(None, max_length=96),
    limit: int = Query(DEFAULT_SYNC_LIMIT, ge=1, le=MAX_SYNC_LIMIT),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    return await MemorySyncService(db).sync(tenant_id, cursor=cursor, limit=limit)


@route_memory.get("/companions", summary="[Memory] 陪伴角色列表")
async def memory_companions(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    rows = await list_companions(db, tenant_id)
    return {
        "items": [serialize_companion(row) for row in rows],
        "colors": list(COMPANION_COLORS),
        "default_id": "amy",
    }


@route_memory.post("/companions", summary="[Memory] 新建陪伴角色")
async def create_memory_companion(
    body: CompanionCreateIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    row = await create_companion(
        db,
        tenant_id,
        name=body.name,
        companion_id=body.id,
        tagline=body.tagline,
        color=body.color,
    )
    return {"item": serialize_companion(row)}


@route_memory.patch("/companions/{companion_id}", summary="[Memory] 更新/归档陪伴角色")
async def update_memory_companion(
    companion_id: str,
    body: CompanionUpdateIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    row = await update_companion(
        db,
        tenant_id,
        companion_id,
        name=body.name,
        tagline=body.tagline,
        color=body.color,
        archived=body.archived,
    )
    return {"item": serialize_companion(row)}


@route_memory.get("/timeline", summary="[Memory] 关系与共同经历时间线")
async def memory_timeline(
    space: str = Query("relationship:amy", max_length=64),
    limit: int = Query(100, ge=1, le=300),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    return await MemoryProjection(db).timeline(tenant_id, space=space, limit=limit)


@route_memory.get("/items", summary="[Memory] 类型化记忆条目列表")
async def list_memory_items(
    status: Optional[str] = Query(None, max_length=24),
    space: Optional[str] = Query(None, max_length=64),
    memory_type: Optional[str] = Query(None, max_length=24),
    q: str = Query("", max_length=200),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    return await MemoryProjection(db).list_items(
        tenant_id, status=status, space=space, memory_type=memory_type,
        q=q, limit=limit, offset=offset,
    )


@route_memory.get("/items/{item_id}", summary="[Memory] 记忆条目详情（含证据/反馈）")
async def get_memory_item(
    item_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    return await MemoryProjection(db).get_detail(tenant_id, item_id)


@route_memory.post("/items", summary="[Memory] 显式记住一条记忆（立即生效/可撤销）")
async def remember_memory(
    body: RememberIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    projection = MemoryProjection(db)
    actor = await projection.actor_name(current_user, tenant_id)
    if body.companion:
        companion_row = await get_companion(
            db, tenant_id, body.companion, allow_archived=False
        )
        companion_id = companion_row.companion_id
    else:
        companion_id = "amy"
    mtype = body.memory_type or pipeline.guess_memory_type(body.text)
    space = body.space or pipeline.guess_space(mtype, body.text, companion_id)
    evidence = [
        {
            "source_kind": body.source_kind or "explicit",
            "source_id": body.source_id or f"explicit:{current_user.id}:{abs(hash(body.text))}",
            "quote": (body.quote or body.text)[:1000],
        }
    ]
    row = await projection.remember(
        tenant_id,
        actor=actor,
        text=body.text,
        memory_type=mtype,
        space=space,
        title=body.title,
        summary=body.summary or body.text[:160],
        evidence=evidence,
        pinned=body.pinned,
    )
    return {"item": item_to_dict(row, public_evidence=True), "message": "已记住"}


@route_memory.patch("/items/{item_id}", summary="[Memory] 编辑/纠错/置顶记忆（用户编辑受保护）")
async def update_memory_item(
    item_id: str,
    body: ItemUpdateIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    projection = MemoryProjection(db)
    actor = await projection.actor_name(current_user, tenant_id)
    changes = body.model_dump(exclude_unset=True)
    row = await projection.update_item(tenant_id, item_id, actor=actor, op="edit", **changes)
    return {"item": item_to_dict(row, public_evidence=True), "message": "已更新"}


@route_memory.post("/items/{item_id}/erase", summary="[Memory] 手动彻底擦除已忘记的记忆（先备份再物理清理）")
async def erase_memory(
    item_id: str,
    body: MemoryEraseIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    return await erase_memory_item(
        db,
        user=current_user,
        tenant_id=tenant_id,
        item_id=item_id,
        confirm=body.confirm,
        reason=body.reason,
    )


@route_memory.delete("/items/{item_id}", summary="[Memory] 忘记并撤回一条记忆（tombstone）")
async def forget_memory_item(
    item_id: str,
    reason: str = Query("用户忘记", max_length=200),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    projection = MemoryProjection(db)
    actor = await projection.actor_name(current_user, tenant_id)
    row = await projection.forget(tenant_id, item_id, actor=actor, reason=reason)
    return {"item": item_to_dict(row, public_evidence=True), "message": "已忘记"}


@route_memory.post("/items/{item_id}/withhold", summary="[Memory] 暂时不提及（withhold，可恢复）")
async def withhold_memory_item(
    item_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    projection = MemoryProjection(db)
    actor = await projection.actor_name(current_user, tenant_id)
    row = await projection.withhold(tenant_id, item_id, actor=actor)
    return {"item": item_to_dict(row, public_evidence=True), "message": "已暂时不提及"}


@route_memory.post("/items/{item_id}/restore-withheld", summary="[Memory] 恢复暂不提及的记忆")
async def restore_withheld_memory(
    item_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    projection = MemoryProjection(db)
    actor = await projection.actor_name(current_user, tenant_id)
    row = await projection.restore_withheld(tenant_id, item_id, actor=actor)
    return {"item": item_to_dict(row, public_evidence=True), "message": "已恢复"}


@route_memory.post("/items/{item_id}/restore-archived", summary="[Memory] 恢复已归档的记忆")
async def restore_archived_memory(
    item_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    projection = MemoryProjection(db)
    actor = await projection.actor_name(current_user, tenant_id)
    row = await projection.restore_archived(tenant_id, item_id, actor=actor)
    return {"item": item_to_dict(row, public_evidence=True), "message": "已恢复"}


@route_memory.post("/items/{item_id}/feedback", summary="[Memory] 记忆使用反馈")
async def feedback_memory_item(
    item_id: str,
    body: FeedbackIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    projection = MemoryProjection(db)
    actor = await projection.actor_name(current_user, tenant_id)
    row = await projection.feedback(
        tenant_id,
        item_id,
        user_id=current_user.id,
        actor=actor,
        signal=body.signal,
        note=body.note,
        source_kind=body.source_kind,
        source_id=body.source_id,
    )
    return {"item": item_to_dict(row, public_evidence=True), "ok": True}


@route_memory.post("/candidates/{item_id}/accept", summary="[Memory] 收录候选为确认记忆")
async def accept_memory_candidate(
    item_id: str,
    body: CandidateAcceptIn | None = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    projection = MemoryProjection(db)
    actor = await projection.actor_name(current_user, tenant_id)
    row = await projection.accept_candidate(
        tenant_id, item_id, actor=actor, text=body.text if body else None
    )
    return {"item": item_to_dict(row, public_evidence=True), "message": "已收录"}


@route_memory.post("/candidates/{item_id}/reject", summary="[Memory] 拒绝候选")
async def reject_memory_candidate(
    item_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    projection = MemoryProjection(db)
    actor = await projection.actor_name(current_user, tenant_id)
    row = await projection.reject_candidate(tenant_id, item_id, actor=actor)
    return {"item": item_to_dict(row, public_evidence=True), "message": "已拒绝"}


@route_memory.get("/conflicts", summary="[Memory] 冲突/待裁决记忆")
async def memory_conflicts(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    return {"conflicts": await MemoryProjection(db).list_conflicts(tenant_id)}


@route_memory.post("/conflicts/{conflict_id}/resolve", summary="[Memory] 裁决冲突")
async def resolve_memory_conflict(
    conflict_id: str,
    body: ConflictResolveIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    projection = MemoryProjection(db)
    actor = await projection.actor_name(current_user, tenant_id)
    return await projection.resolve_conflict(
        tenant_id, conflict_id, actor=actor, action=body.action, note=body.note
    )


@route_memory.get("/recall", summary="[Memory] 按目标召回记忆（预算内）")
async def memory_recall_popup(
    q: str = Query("", max_length=2000),
    limit: int = Query(4, ge=1, le=6),
    companion: Optional[str] = Query("amy", max_length=32),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    cid = normalize_companion_id(companion)
    pack = await recall_for_user(
        db, current_user, q, limit=limit, companion_id=cid
    )
    items = public_items(pack, limit=limit)
    return {"items": items, "count": len(items), "chars": pack.get("chars", 0)}


@route_memory.post("/command", summary="[Memory] 自然语言记忆指令（记住/更正/忘记/别用）")
async def memory_command(
    body: CommandIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    if body.companion:
        companion_row = await get_companion(
            db, tenant_id, body.companion, allow_archived=False
        )
        command_companion = companion_row.companion_id
    else:
        command_companion = "amy"
    result = await pipeline.handle_explicit_command(
        db,
        user=current_user,
        tenant_id=tenant_id,
        text=body.text,
        companion_id=command_companion,
        source={
            "source_kind": body.source_kind,
            "source_id": body.source_id,
            "quote": body.text,
            "conversation_id": body.conversation_id,
            "message_id": body.message_id,
        },
    )
    if result is None:
        raise HTTPException(status_code=422, detail="不是可识别的记忆指令")
    return result


@route_memory.post("/maintain", summary="[Memory] 立即执行整理（简化版 Dreaming）")
async def maintain_memory_now(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    job = await enqueue_manual_maintain(db, user=current_user)
    if job is None:
        raise HTTPException(status_code=400, detail="当前账号没有个人记忆租户")
    return {"job": _job_dict(job)}


@route_memory.get("/jobs", summary="[Memory] 记忆后台任务列表")
async def memory_jobs(
    limit: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    rows = (
        await db.execute(
            select(PersonalMemoryJob)
            .where(PersonalMemoryJob.tenant_id == tenant_id)
            .order_by(PersonalMemoryJob.created_at.desc())
            .limit(limit)
        )
    ).scalars().all()
    return {"items": [_job_dict(row) for row in rows]}


@route_memory.post("/jobs/{job_id}/rollback", summary="[Memory] 回滚已完成的记忆整理任务")
async def rollback_memory_maintenance(
    job_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    job = await db.get(PersonalMemoryJob, job_id)
    if job is None or int(job.tenant_id) != int(tenant_id):
        raise HTTPException(status_code=404, detail="整理任务不存在")
    projection = MemoryProjection(db)
    actor = await projection.actor_name(current_user, tenant_id)
    result = await rollback_maintenance(db, tenant_id, job, actor=actor)
    result.pop("changes", None)
    return result


@route_memory.get("/health", summary="[Memory] 记忆健康/最近整理摘要")
async def memory_health_route(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    return await memory_health(db, tenant_id, user=current_user)


@route_memory.post("/rebuild", summary="[Memory] 从账本重建记忆投影")
async def rebuild_memory_projection(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    return await MemoryProjection(db).rebuild(tenant_id)


@route_memory.get("/export", summary="[Memory] 导出版本化记忆数据（可携带）")
async def export_memory_data(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    return await MemoryProjection(db).export_data(tenant_id)


@route_memory.post("/import", summary="[Memory] 导入记忆（默认 dry-run 校验）")
async def import_memory_data(
    body: MemoryImportIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id = await _tenant(db, current_user)
    return await MemoryProjection(db).import_data(
        tenant_id, body.data, actor=f"user:{current_user.id}", dry_run=body.dry_run
    )


@route_memory.get("/settings", summary="[Memory] 自动维护与默认注入偏好")
async def get_memory_settings(
    current_user: User = Depends(get_current_user),
):
    raw = (current_user.preferences or {}).get("memory")
    return normalize_memory_preferences_for_response(raw)


@route_memory.patch("/settings", summary="[Memory] 更新自动维护与默认注入偏好")
async def update_memory_settings(
    body: MemorySettingsIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    user = await db.get(User, current_user.id)
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    prefs = dict(user.preferences or {})
    try:
        prefs["memory"] = normalize_memory_preferences(body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    user.preferences = prefs
    await db.commit()
    return prefs["memory"]
