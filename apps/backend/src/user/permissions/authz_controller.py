"""统一授权（组 / break-glass）API。"""

from __future__ import annotations

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.client import get_relation_db
from src.middleware.tags import ControllerTag
from src.models import AuthzGroup, TenantMember, User
from src.user.auth.service import get_current_user, is_admin

from .authz import AuthzService

route_authz = APIRouter(prefix="/authz", tags=[ControllerTag.user])


def get_authz_service(db: AsyncSession = Depends(get_relation_db)) -> AuthzService:
    return AuthzService(db)


class GroupCreateIn(BaseModel):
    tenant_id: Optional[int] = None
    name: str = Field(..., min_length=1, max_length=120)


class GroupMemberIn(BaseModel):
    tenant_id: Optional[int] = None
    user_id: int


class BreakGlassIn(BaseModel):
    tenant_id: int
    reason: str = Field(..., min_length=4, max_length=1000)
    scope_type: str = Field("tenant", pattern="^(tenant|database|workspace)$")
    scope_id: Optional[str] = Field(None, max_length=128)
    duration_minutes: int = Field(60, ge=5, le=240)


class BreakGlassDecideIn(BaseModel):
    approve: bool
    note: str = Field("", max_length=500)
    ttl_minutes: int = Field(60, ge=5, le=240)


async def _require_tenant_manager(
    db: AsyncSession, user: User, tenant_id: int
) -> None:
    if is_admin(user):
        return
    row = await db.scalar(
        select(TenantMember.id).where(
            TenantMember.tenant_id == tenant_id,
            TenantMember.user_id == user.id,
            TenantMember.role.in_(("owner", "admin")),
        )
    )
    if row is None:
        raise HTTPException(status_code=403, detail="仅管理员或该租户所有者/管理员可操作")


async def _load_group(db: AsyncSession, group_id: str) -> AuthzGroup:
    try:
        gid = UUID(group_id)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="组不存在") from exc
    group = await db.get(AuthzGroup, gid)
    if group is None:
        raise HTTPException(status_code=404, detail="组不存在")
    return group


@route_authz.post("/groups", summary="[Authz] 创建租户内授权组")
async def create_group(
    body: GroupCreateIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
    service: AuthzService = Depends(get_authz_service),
):
    tenant_id = body.tenant_id or current_user.tenant_id
    if tenant_id is None:
        raise HTTPException(status_code=422, detail="缺少租户")
    await _require_tenant_manager(db, current_user, tenant_id)
    row = await service.create_group(
        tenant_id=tenant_id, name=body.name, created_by=current_user.id
    )
    return {"id": str(row.id), "tenant_id": row.tenant_id, "name": row.name}


@route_authz.post("/groups/{group_id}/members", summary="[Authz] 添加组成员")
async def add_group_member(
    group_id: str,
    body: GroupMemberIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
    service: AuthzService = Depends(get_authz_service),
):
    group = await _load_group(db, group_id)
    if body.tenant_id is not None and body.tenant_id != group.tenant_id:
        raise HTTPException(status_code=409, detail="组不属于该租户")
    await _require_tenant_manager(db, current_user, group.tenant_id)
    added = await service.add_group_member(
        tenant_id=group.tenant_id, group_id=group.id, user_id=body.user_id
    )
    return {"ok": True, "added": added}


@route_authz.delete("/groups/{group_id}/members/{user_id}", summary="[Authz] 移除组成员")
async def remove_group_member(
    group_id: str,
    user_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
    service: AuthzService = Depends(get_authz_service),
):
    group = await _load_group(db, group_id)
    await _require_tenant_manager(db, current_user, group.tenant_id)
    removed = await service.remove_group_member(
        tenant_id=group.tenant_id, group_id=group.id, user_id=user_id
    )
    return {"ok": True, "removed": removed}


@route_authz.post("/break-glass", summary="[Authz] 申请临时读取租户内容（需审批）")
async def request_break_glass(
    body: BreakGlassIn,
    current_user: User = Depends(get_current_user),
    service: AuthzService = Depends(get_authz_service),
):
    row = await service.request_break_glass(
        current_user,
        tenant_id=body.tenant_id,
        reason=body.reason,
        scope_type=body.scope_type,
        scope_id=body.scope_id,
        duration_minutes=body.duration_minutes,
    )
    return service.serialize_break_glass(row)


@route_authz.post("/break-glass/{request_id}/decide", summary="[Authz] 审批 break-glass 申请")
async def decide_break_glass(
    request_id: str,
    body: BreakGlassDecideIn,
    current_user: User = Depends(get_current_user),
    service: AuthzService = Depends(get_authz_service),
):
    row = await service.decide_break_glass(
        request_id,
        current_user,
        approve=body.approve,
        note=body.note,
        ttl_minutes=body.ttl_minutes,
    )
    return service.serialize_break_glass(row)


@route_authz.get("/break-glass", summary="[Authz] break-glass 申请列表")
async def list_break_glass(
    tenant_id: Optional[int] = Query(None),
    current_user: User = Depends(get_current_user),
    service: AuthzService = Depends(get_authz_service),
):
    rows = await service.list_break_glass(user=current_user, tenant_id=tenant_id)
    return [service.serialize_break_glass(row) for row in rows]
