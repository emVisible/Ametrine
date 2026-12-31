"""受限移动 API：设备令牌只允许收件箱主路径与推送订阅。"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, Query, Request
from redis import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from src.build.dsh import EngineSupervisor, get_supervisor
from src.client import get_redis, get_relation_db
from src.models import User
from src.pa.dto import AttentionRespondIn, TaskControlIn
from src.pa.service import PaTaskService
from src.user.auth.service import get_current_user

from . import artifacts, dispatch, memory as mobile_memory, projects as mobile_projects, push, views
from .auth import MobileContext, get_mobile_context
from .dto import (
    MobileProjectMessageIn,
    MobileTaskCreateIn,
    NativePushTokenDeleteIn,
    NativePushTokenIn,
    PairIn,
    PairingCodeIn,
    PushSubscriptionIn,
    PushUnsubscribeIn,
)
from .service import (
    MobileDeviceService,
    MobilePushService,
    default_pairing_base_url,
    pair_url_configured,
    serialize_device,
)

route_mobile = APIRouter(prefix="/mobile", tags=["Mobile"])


def _client_ip(request: Request) -> str:
    client = getattr(request, "client", None)
    host = getattr(client, "host", None)
    return str(host or "unknown")


@route_mobile.post("/pairing-codes", summary="[Mobile] 生成一次性移动配对码")
async def mobile_create_pairing_code(
    body: Optional[PairingCodeIn] = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
    redis_client: Redis = Depends(get_redis),
) -> dict[str, Any]:
    return await MobileDeviceService(db, redis_client).create_pairing_code(
        user, base_url=body.base_url if body is not None else None
    )


@route_mobile.get("/devices", summary="[Mobile] 我的移动设备列表")
async def mobile_list_devices(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    service = MobileDeviceService(db)
    devices = await service.list_devices(user)
    return {
        "devices": devices,
        "push": push.public_push_config(),
        "pair_url_configured": pair_url_configured(),
        "pair_base_url": default_pairing_base_url(),
    }


@route_mobile.delete("/devices/{device_id}", summary="[Mobile] 撤销移动设备")
async def mobile_revoke_device(
    device_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await MobileDeviceService(db).revoke_device(user, device_id)


@route_mobile.post("/pair", summary="[Mobile] 用一次性配对码换取设备令牌")
async def mobile_pair(
    body: PairIn,
    request: Request,
    db: AsyncSession = Depends(get_relation_db),
    redis_client: Redis = Depends(get_redis),
) -> dict[str, Any]:
    return await MobileDeviceService(db, redis_client).pair_device(
        body.code, body.device_name, _client_ip(request)
    )


@route_mobile.get("/me", summary="[Mobile] 当前设备与用户摘要")
async def mobile_me(ctx: MobileContext = Depends(get_mobile_context)) -> dict[str, Any]:
    return {
        "user": {"id": ctx.user.id, "name": ctx.user.name},
        "device": serialize_device(ctx.device),
    }


@route_mobile.get("/config", summary="[Mobile] 移动客户端配置（推送是否可用）")
async def mobile_config(
    _ctx: MobileContext = Depends(get_mobile_context),
) -> dict[str, Any]:
    return push.public_push_config()


@route_mobile.get("/inbox", summary="[Mobile] 收件箱：待处理注意力与最近任务")
async def mobile_inbox(
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    service = PaTaskService(db)
    attentions = await service.list_attention(ctx.user, status="pending", limit=50)
    tasks = await service.list_tasks(ctx.user, limit=20)
    return views.project_inbox(attentions, tasks)


@route_mobile.post("/tasks", summary="[Mobile] 快速派发任务（设备令牌、幂等、限额）")
async def mobile_task_create(
    body: MobileTaskCreateIn,
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
    supervisor: EngineSupervisor = Depends(get_supervisor),
) -> dict[str, Any]:
    return await dispatch.create_mobile_task(
        db, ctx, body, supervisor=supervisor
    )


@route_mobile.get("/dispatch-options", summary="[Mobile] 快速派发选项（项目/预设）")
async def mobile_dispatch_options(
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await dispatch.get_dispatch_options(db, ctx.user)


@route_mobile.get("/projects", summary="[Mobile] 项目列表摘要")
async def mobile_projects_list(
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await mobile_projects.list_projects(db, ctx)


@route_mobile.get("/projects/{workspace_id}", summary="[Mobile] 项目详情摘要")
async def mobile_project_detail(
    workspace_id: str,
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await mobile_projects.get_project(db, ctx, workspace_id)


@route_mobile.get(
    "/projects/{workspace_id}/sessions/{session_id}/checkpoints",
    summary="[Mobile] 会话检查点分页",
)
async def mobile_project_checkpoints(
    workspace_id: str,
    session_id: str,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await mobile_projects.list_checkpoints(
        db, ctx, workspace_id, session_id, limit=limit, offset=offset
    )


@route_mobile.post(
    "/projects/{workspace_id}/messages",
    summary="[Mobile] 给项目主会话（或指定会话）发送消息",
)
async def mobile_project_message(
    workspace_id: str,
    body: MobileProjectMessageIn,
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
    supervisor: EngineSupervisor = Depends(get_supervisor),
) -> dict[str, Any]:
    return await mobile_projects.send_main_message(
        db, ctx, workspace_id, body, supervisor=supervisor
    )


@route_mobile.get("/memory/recall", summary="[Mobile] 按目标召回可引用的个人记忆")
async def mobile_memory_recall(
    q: str = Query("", max_length=2000),
    limit: int = Query(5, ge=1, le=8),
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await dispatch.memory_recall(db, ctx, q, limit=limit)


@route_mobile.get("/memory/sync", summary="[Mobile] 增量同步个人记忆（游标/变更/删除）")
async def mobile_memory_sync(
    cursor: Optional[str] = Query(None, max_length=96),
    limit: int = Query(200, ge=1, le=500),
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
):
    return await mobile_memory.sync(db, ctx, cursor=cursor, limit=limit)


@route_mobile.get("/memory/companions", summary="[Mobile] 记忆陪伴角色列表")
async def mobile_memory_companions(
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await mobile_memory.companions(db, ctx)


@route_mobile.get("/memory/digest", summary="[Mobile] 记忆关系/核心摘要")
async def mobile_memory_digest(
    companion: str = Query("amy", max_length=32),
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await mobile_memory.digest(db, ctx, companion=companion)


@route_mobile.get("/memory/timeline", summary="[Mobile] 关系记忆时间线")
async def mobile_memory_timeline(
    companion: str = Query("amy", max_length=32),
    limit: int = Query(100, ge=1, le=300),
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await mobile_memory.timeline(db, ctx, companion=companion, limit=limit)


@route_mobile.get("/memory/items", summary="[Mobile] 记忆条目列表")
async def mobile_memory_items(
    status: Optional[str] = Query(None, max_length=24),
    space: Optional[str] = Query(None, max_length=64),
    memory_type: Optional[str] = Query(None, max_length=24),
    q: str = Query("", max_length=200),
    limit: int = Query(100, ge=1, le=200),
    offset: int = Query(0, ge=0),
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await mobile_memory.items(
        db, ctx, status=status, space=space, memory_type=memory_type,
        q=q, limit=limit, offset=offset,
    )


@route_mobile.post("/memory/items", summary="[Mobile] 手动记住一条记忆")
async def mobile_memory_remember(
    body: mobile_memory.MobileRememberIn,
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await mobile_memory.remember(db, ctx, body)


@route_mobile.get("/memory/conflicts", summary="[Mobile] 冲突待裁决记忆")
async def mobile_memory_conflicts(
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await mobile_memory.conflicts(db, ctx)


@route_mobile.post("/memory/conflicts/{conflict_id}/resolve", summary="[Mobile] 裁决记忆冲突")
async def mobile_memory_resolve_conflict(
    conflict_id: str,
    body: mobile_memory.MobileConflictResolveIn,
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await mobile_memory.resolve_conflict(db, ctx, conflict_id, body)


@route_mobile.post("/memory/candidates/{item_id}/accept", summary="[Mobile] 收录记忆候选")
async def mobile_memory_accept_candidate(
    item_id: str,
    body: Optional[mobile_memory.MobileCandidateAcceptIn] = None,
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await mobile_memory.accept_candidate(db, ctx, item_id, body)


@route_mobile.post("/memory/candidates/{item_id}/reject", summary="[Mobile] 拒绝记忆候选")
async def mobile_memory_reject_candidate(
    item_id: str,
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await mobile_memory.reject_candidate(db, ctx, item_id)


@route_mobile.post("/memory/items/{item_id}/feedback", summary="[Mobile] 记忆反馈")
async def mobile_memory_feedback(
    item_id: str,
    body: mobile_memory.MobileFeedbackIn,
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await mobile_memory.feedback(db, ctx, item_id, body)


@route_mobile.post("/memory/items/{item_id}/withhold", summary="[Mobile] 暂时不提及记忆")
async def mobile_memory_withhold(
    item_id: str,
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await mobile_memory.withhold(db, ctx, item_id)


@route_mobile.post("/memory/items/{item_id}/restore-withheld", summary="[Mobile] 恢复暂不提及记忆")
async def mobile_memory_restore_withheld(
    item_id: str,
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await mobile_memory.restore_withheld(db, ctx, item_id)


@route_mobile.delete("/memory/items/{item_id}", summary="[Mobile] 忘记并撤回记忆")
async def mobile_memory_forget(
    item_id: str,
    reason: str = Query("用户忘记", max_length=200),
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await mobile_memory.forget(db, ctx, item_id, reason=reason)


@route_mobile.post("/memory/items/{item_id}/erase", summary="[Mobile] 手动彻底擦除已忘记记忆")
async def mobile_memory_erase(
    item_id: str,
    body: mobile_memory.MobileEraseIn,
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await mobile_memory.erase(db, ctx, item_id, body)


@route_mobile.get("/tasks", summary="[Mobile] 任务列表（投影字段）")
async def mobile_tasks(
    stage: Optional[str] = Query(None, max_length=32),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    payload = await PaTaskService(db).list_tasks(
        ctx.user, stage=stage, limit=limit, offset=offset
    )
    return views.project_task_list(payload)


@route_mobile.get("/tasks/{task_id}", summary="[Mobile] 任务详情（投影字段）")
async def mobile_task_detail(
    task_id: str,
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    detail = await PaTaskService(db).get_task(ctx.user, task_id)
    return views.project_task_detail(detail)


@route_mobile.get("/tasks/{task_id}/artifacts", summary="[Mobile] 任务产物列表")
async def mobile_task_artifacts(
    task_id: str,
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await artifacts.list_task_artifacts(db, ctx.user, task_id)


@route_mobile.get(
    "/tasks/{task_id}/artifacts/{artifact_id}/content",
    summary="[Mobile] 任务文本产物内容预览",
)
async def mobile_task_artifact_content(
    task_id: str,
    artifact_id: str,
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await artifacts.task_artifact_content(
        db, ctx.user, task_id, artifact_id
    )


@route_mobile.post("/tasks/{task_id}/control", summary="[Mobile] 任务控制（阶段性动作）")
async def mobile_task_control(
    task_id: str,
    body: TaskControlIn,
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
    supervisor: EngineSupervisor = Depends(get_supervisor),
) -> dict[str, Any]:
    result = await PaTaskService(db).control_task(
        ctx.user, task_id, body, supervisor=supervisor
    )
    return views.project_task_detail(result)


@route_mobile.post(
    "/attention/{attention_id}/respond",
    summary="[Mobile] 回答/批准注意力",
)
async def mobile_respond_attention(
    attention_id: str,
    body: AttentionRespondIn,
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
    supervisor: EngineSupervisor = Depends(get_supervisor),
) -> dict[str, Any]:
    result = await PaTaskService(db).respond_attention(
        ctx.user, attention_id, body, supervisor=supervisor
    )
    return views.project_attention(result)


@route_mobile.post("/push/subscriptions", summary="[Mobile] 登记当前设备的 Web Push 订阅")
async def mobile_push_subscribe(
    body: PushSubscriptionIn,
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await MobilePushService(db).subscribe(ctx.user, ctx.device, body)


@route_mobile.delete("/push/subscriptions", summary="[Mobile] 取消当前设备的 Web Push 订阅")
async def mobile_push_unsubscribe(
    body: PushUnsubscribeIn,
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await MobilePushService(db).unsubscribe(
        ctx.user, ctx.device, body.endpoint
    )


@route_mobile.post(
    "/push/native-tokens",
    summary="[Mobile] 登记当前设备的原生推送 token（Amy/Expo）",
)
async def mobile_push_native_register(
    body: NativePushTokenIn,
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await MobilePushService(db).subscribe_native(ctx.user, ctx.device, body)


@route_mobile.delete(
    "/push/native-tokens",
    summary="[Mobile] 注销当前设备的原生推送 token",
)
async def mobile_push_native_unregister(
    body: NativePushTokenDeleteIn,
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await MobilePushService(db).unsubscribe_native(
        ctx.user, ctx.device, body.token
    )


@route_mobile.post("/logout", summary="[Mobile] 注销当前移动设备")
async def mobile_logout(
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await MobileDeviceService(db).revoke_device(ctx.user, str(ctx.device.id))
