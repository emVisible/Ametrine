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

from . import artifacts, dispatch, push, views
from .auth import MobileContext, get_mobile_context
from .dto import (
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


@route_mobile.get("/memory/recall", summary="[Mobile] 按目标召回可引用的个人记忆")
async def mobile_memory_recall(
    q: str = Query("", max_length=2000),
    limit: int = Query(5, ge=1, le=8),
    ctx: MobileContext = Depends(get_mobile_context),
    db: AsyncSession = Depends(get_relation_db),
) -> dict[str, Any]:
    return await dispatch.memory_recall(db, ctx, q, limit=limit)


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
