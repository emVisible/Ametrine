"""设备身份与能力令牌 API：/api/devices、/api/capabilities。"""

from __future__ import annotations

from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from src.client import get_relation_db
from src.middleware.tags import ControllerTag
from src.models import User
from src.user.auth.service import get_current_user

from .device import DeviceService, serialize_device
from .service import CapabilityService

route_device = APIRouter(prefix="/devices", tags=[ControllerTag.user])
route_capability = APIRouter(prefix="/capabilities", tags=[ControllerTag.user])


class DeviceCreateIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    kind: str = Field("desktop", pattern="^(desktop|mobile|runtime|agent)$")
    public_key: Optional[str] = Field(None, max_length=4096)
    trust_level: str = Field("trusted", pattern="^(trusted|standard|limited)$")
    meta: dict[str, Any] = Field(default_factory=dict)


class DeviceRotateIn(BaseModel):
    public_key: str = Field(..., min_length=1, max_length=4096)


class CapabilityIssueIn(BaseModel):
    device_id: Optional[str] = Field(None, max_length=64)
    tenant_id: Optional[int] = Field(None, ge=1)
    audience: str = Field("generic", min_length=1, max_length=128)
    scopes: list[str] = Field(default_factory=lambda: ["read"], min_length=1, max_length=32)
    ttl_seconds: int = Field(3600, ge=1, le=86400)
    workspace_id: Optional[str] = Field(None, max_length=64)
    session_id: Optional[str] = Field(None, max_length=128)
    parent_jti: Optional[str] = Field(None, max_length=64)
    act: list[dict[str, Any]] = Field(default_factory=list, max_length=16)
    meta: dict[str, Any] = Field(default_factory=dict)


@route_device.get("", summary="[Device] 我的设备列表")
async def list_devices(
    include_revoked: bool = Query(False),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await DeviceService(db).list_devices(
        current_user, include_revoked=include_revoked
    )


@route_device.post("", summary="[Device] 注册设备（可登记公钥）")
async def register_device(
    body: DeviceCreateIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    row = await DeviceService(db).register(
        current_user,
        name=body.name,
        kind=body.kind,
        public_key=body.public_key,
        trust_level=body.trust_level,
        meta=body.meta,
    )
    return serialize_device(row, include_public_key=True)


@route_device.post("/{device_id}/keys", summary="[Device] 轮换设备公钥（旧密钥能力令牌失效）")
async def rotate_device_key(
    device_id: str,
    body: DeviceRotateIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    row = await DeviceService(db).rotate_key(
        current_user, device_id, body.public_key
    )
    return serialize_device(row, include_public_key=True)


@route_device.delete("/{device_id}", summary="[Device] 吊销设备（联动撤销关联能力令牌与移动配对）")
async def revoke_device(
    device_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await DeviceService(db).revoke(current_user, device_id)


@route_capability.post("", summary="[Capability] 签发短期能力令牌（可绑定设备/会话）")
async def issue_capability(
    body: CapabilityIssueIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    active_tenant = getattr(current_user, "tenant_id", None)
    tenant_id = body.tenant_id if body.tenant_id is not None else active_tenant
    if (
        active_tenant is not None
        and tenant_id is not None
        and int(tenant_id) != int(active_tenant)
    ):
        raise HTTPException(status_code=403, detail="只能为当前活动租户签发能力令牌")
    workspace_id: str | None = None
    if body.workspace_id is not None:
        try:
            workspace_id = str(UUID(str(body.workspace_id)))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="workspace_id 不合法") from exc
    issued = await CapabilityService(db).issue(
        user=current_user,
        tenant_id=tenant_id,
        scopes=body.scopes,
        audience=body.audience,
        ttl_seconds=body.ttl_seconds,
        device_id=body.device_id,
        workspace_id=workspace_id,
        session_id=body.session_id,
        parent_jti=body.parent_jti,
        act=body.act,
        created_by=current_user.id,
        meta=body.meta,
    )
    ctx = issued.context
    return {
        "token": issued.token,
        "jti": issued.jti,
        "expires_at": issued.expires_at.isoformat(),
        "tenant_id": ctx.tenant_id,
        "device_id": ctx.device_id,
        "workspace_id": ctx.workspace_id,
        "session_id": ctx.session_id,
        "audience": ctx.audience,
        "scopes": list(ctx.scopes),
        "act": list(ctx.act),
        "acl_epoch": ctx.acl_epoch,
    }


@route_capability.get("", summary="[Capability] 我签发的未撤销能力令牌")
async def list_capabilities(
    include_revoked: bool = Query(False),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    return await CapabilityService(db).list_grants(
        current_user.id, include_revoked=include_revoked
    )


@route_capability.delete("/{jti}", summary="[Capability] 撤销我的能力令牌")
async def revoke_capability(
    jti: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
):
    revoked = await CapabilityService(db).revoke_jti(
        jti, reason="user_revoked", owner_user_id=current_user.id
    )
    return {"ok": True, "jti": jti, "revoked": revoked}
