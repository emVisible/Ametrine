"""离线能力 API：授权包、离线文档/op-log 同步、冲突处理、密钥与加密备份。"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from src.client import get_relation_db
from src.middleware.tags import ControllerTag
from src.models import User
from src.user.auth.service import get_current_user

from .authz import (
    ALLOWED_OFFLINE_SCOPES,
    DEFAULT_OFFLINE_TTL_SECONDS,
    MAX_OFFLINE_TTL_SECONDS,
    OfflineAuthzService,
    personal_tenant_for,
)
from .backup import BackupService, TenantKeyService
from .dto import ConflictResolveIn, OfflineDocIn, OfflinePackCreateIn, OfflineSyncIn
from .sync import OfflineSyncService

route_offline = APIRouter(
    prefix="/offline",
    tags=[ControllerTag.personal],
    dependencies=[Depends(get_current_user)],
)


@route_offline.get("/overview", summary="[Offline] 个人离线能力总览")
async def offline_overview(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id, _tenant = await personal_tenant_for(db, current_user)
    packs = await OfflineAuthzService(db).list_packs(current_user)
    sync = OfflineSyncService(db)
    docs = await sync.list_docs(tenant_id)
    conflicts = await sync.list_conflicts(tenant_id, unresolved_only=True)
    key = await TenantKeyService(db).get_info(tenant_id)
    backups = await BackupService(db).list_backups(tenant_id)
    return {
        "tenant_id": tenant_id,
        "packs": packs,
        "docs": docs,
        "conflicts": conflicts,
        "key": key,
        "backups": backups,
        "limits": {
            "default_ttl_seconds": DEFAULT_OFFLINE_TTL_SECONDS,
            "max_ttl_seconds": MAX_OFFLINE_TTL_SECONDS,
            "allowed_scopes": list(ALLOWED_OFFLINE_SCOPES),
        },
        "server_time": datetime.now(timezone.utc).isoformat(),
    }


@route_offline.post("/packs", summary="[Offline] 签发签名离线授权包（TTL/epoch/scope）")
async def offline_pack_create(
    body: OfflinePackCreateIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    issued = await OfflineAuthzService(db).issue(
        current_user,
        ttl_seconds=body.ttl_seconds,
        scopes=body.scopes,
        device_id=body.device_id,
        meta=body.meta,
    )
    if body.include_snapshot:
        issued["snapshot"] = {
            "tenant_id": issued["tenant_id"],
            "acl_epoch": issued["acl_epoch"],
            "docs": await OfflineSyncService(db).list_docs(issued["tenant_id"]),
        }
    return issued


@route_offline.get("/packs", summary="[Offline] 我的离线授权包")
async def offline_pack_list(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await OfflineAuthzService(db).list_packs(current_user)


@route_offline.delete("/packs/{jti}", summary="[Offline] 撤销离线授权包")
async def offline_pack_revoke(
    jti: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    revoked = await OfflineAuthzService(db).revoke(current_user, jti)
    return {"ok": True, "jti": jti, "revoked": revoked}


@route_offline.get("/docs", summary="[Offline] 个人离线文档当前快照")
async def offline_docs_list(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id, _tenant = await personal_tenant_for(db, current_user)
    return {
        "tenant_id": tenant_id,
        "docs": await OfflineSyncService(db).list_docs(tenant_id),
    }


@route_offline.post("/docs", summary="[Offline] 在线新建离线文档")
async def offline_doc_create(
    body: OfflineDocIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id, _tenant = await personal_tenant_for(db, current_user)
    return await OfflineSyncService(db).create_doc(
        current_user,
        tenant_id,
        title=body.title,
        body=body.body,
        tags=body.tags,
    )


@route_offline.post("/sync", summary="[Offline] 重连复核并合并离线 op-log")
async def offline_sync(
    body: OfflineSyncIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id, _tenant = await personal_tenant_for(db, current_user)
    ctx = await OfflineAuthzService(db).verify(
        body.pack,
        user=current_user,
        required_scopes=("offline:write",),
        tenant_id=tenant_id,
    )
    return await OfflineSyncService(db).sync(current_user, ctx, body.ops)


@route_offline.get("/conflicts", summary="[Offline] 我的离线同步冲突（默认未处理）")
async def offline_conflicts_list(
    unresolved: bool = True,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id, _tenant = await personal_tenant_for(db, current_user)
    return await OfflineSyncService(db).list_conflicts(
        tenant_id, unresolved_only=unresolved
    )


@route_offline.post(
    "/conflicts/{op_id}/resolve", summary="[Offline] 处理隔离冲突（保留当前/应用离线）"
)
async def offline_conflict_resolve(
    op_id: str,
    body: ConflictResolveIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id, _tenant = await personal_tenant_for(db, current_user)
    return await OfflineSyncService(db).resolve_conflict(
        current_user, tenant_id, op_id, action=body.action
    )


@route_offline.get("/keys", summary="[Offline] 个人租户根密钥/空间密钥层级元数据")
async def offline_keys_info(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id, _tenant = await personal_tenant_for(db, current_user)
    return await TenantKeyService(db).get_info(tenant_id)


@route_offline.post("/keys/rotate", summary="[Offline] 轮换租户根密钥（旧版本保留解密旧备份）")
async def offline_keys_rotate(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id, _tenant = await personal_tenant_for(db, current_user)
    return await TenantKeyService(db).rotate(current_user, tenant_id)


@route_offline.post("/backups", summary="[Offline] 生成加密离线备份（AES-256-GCM）")
async def offline_backup_create(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id, _tenant = await personal_tenant_for(db, current_user)
    return await BackupService(db).create(current_user, tenant_id)


@route_offline.get("/backups", summary="[Offline] 加密离线备份列表")
async def offline_backup_list(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id, _tenant = await personal_tenant_for(db, current_user)
    return await BackupService(db).list_backups(tenant_id)


@route_offline.get("/backups/{name}", summary="[Offline] 下载加密离线备份（密文）")
async def offline_backup_download(
    name: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id, _tenant = await personal_tenant_for(db, current_user)
    path = BackupService(db).path_for(tenant_id, name)
    if path is None:
        raise HTTPException(status_code=404, detail="加密备份不存在")
    return FileResponse(path, media_type="application/json", filename=name)


@route_offline.get(
    "/backups/{name}/verify", summary="[Offline] 校验加密离线备份可解密与内容计数"
)
async def offline_backup_verify(
    name: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    tenant_id, _tenant = await personal_tenant_for(db, current_user)
    return await BackupService(db).verify(tenant_id, name)
