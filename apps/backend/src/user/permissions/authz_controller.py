"""统一授权（组 / break-glass）API。"""

from __future__ import annotations

from datetime import datetime
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.authz_policy import CAP_ACL_MANAGE, tenant_has_capability
from src.client import get_relation_db
from src.middleware.tags import ControllerTag
from src.relation.chunk_acl import content_anchor
from src.models import (
    AuthzGroup,
    AuthzRelation,
    Collection,
    Database,
    Document,
    DocumentChunk,
    TenantMember,
    User,
)
from src.user.auth.service import get_current_user, is_admin

from .authz import AuthzService
from .service import PermissionService, get_permission_service

route_authz = APIRouter(prefix="/authz", tags=[ControllerTag.user])


def get_authz_service(db: AsyncSession = Depends(get_relation_db)) -> AuthzService:
    return AuthzService(db)


@route_authz.get("/groups", summary="[Authz] 租户授权组列表（含成员）")
async def list_groups(
    tenant_id: Optional[int] = Query(None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
    service: AuthzService = Depends(get_authz_service),
):
    tid = tenant_id or current_user.tenant_id
    if tid is None:
        raise HTTPException(status_code=422, detail="缺少租户")
    await _require_tenant_manager(db, current_user, tid)
    return await service.list_groups(tid)


@route_authz.delete("/groups/{group_id}", summary="[Authz] 删除授权组并清理其授权")
async def delete_group(
    group_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
    service: AuthzService = Depends(get_authz_service),
):
    group = await _load_group(db, group_id)
    await _require_tenant_manager(db, current_user, group.tenant_id)
    await service.delete_group(tenant_id=group.tenant_id, group_id=group.id)
    return {"ok": True}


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
    """ACL/组/待复核管理入口：平台管理员或具备 acl.manage 能力的租户成员。"""
    if is_admin(user):
        return
    if not await tenant_has_capability(
        db, user.id, tenant_id, CAP_ACL_MANAGE
    ):
        raise HTTPException(status_code=403, detail="仅管理员或具备 ACL 管理能力的租户成员可操作")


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


@route_authz.get("/principals", summary="[Authz] 可授权主体（租户成员与授权组）")
async def list_principals(
    tenant_id: Optional[int] = Query(None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
    service: AuthzService = Depends(get_authz_service),
):
    tid = tenant_id or current_user.tenant_id
    if tid is None:
        raise HTTPException(status_code=422, detail="缺少租户")
    await _require_tenant_manager(db, current_user, tid)
    members = (
        await db.execute(
            select(TenantMember.user_id, TenantMember.role, User.name, User.is_active)
            .join(User, User.id == TenantMember.user_id)
            .where(TenantMember.tenant_id == tid)
            .order_by(User.name)
        )
    ).all()
    users: dict[int, dict] = {}
    for uid, role, name, active in members:
        users[int(uid)] = {
            "id": int(uid),
            "name": name,
            "role": role,
            "source": "member",
            "is_active": bool(active),
        }
    return {
        "tenant_id": tid,
        "users": sorted(users.values(), key=lambda item: item["name"]),
        "groups": await service.list_groups(tid),
    }


@route_authz.get("/resource", summary="[Authz] 资源 ACL 元数据（需 manage 权限）")
async def get_resource_acl(
    resource_type: str = Query(..., pattern="^(database|collection|document|chunk|workspace)$"),
    resource_id: str = Query(..., min_length=1, max_length=128),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
    perm_service: PermissionService = Depends(get_permission_service),
):
    tenant_id = await _resolve_acl_target(
        db, perm_service, current_user, resource_type, resource_id, permission="manage"
    )
    inherit_acl: bool | None = None
    anchor: dict = {}
    pending_review = False
    if resource_type == "collection":
        row = await db.get(Collection, int(resource_id))
        if row is None:
            raise HTTPException(status_code=404, detail="集合不存在")
        inherit_acl = bool(row.inherit_acl)
    elif resource_type == "database":
        inherit_acl = None
    elif resource_type == "document":
        row = await db.get(Document, UUID(resource_id))
        if row is None:
            raise HTTPException(status_code=404, detail="文档不存在")
        inherit_acl = bool(row.inherit_acl)
    elif resource_type == "chunk":
        doc_id, chunk_id = resource_id.split(":", 1)
        row = (
            await db.execute(
                select(DocumentChunk).where(
                    DocumentChunk.doc_id == UUID(doc_id),
                    DocumentChunk.id == int(chunk_id),
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="分块不存在")
        inherit_acl = bool(row.inherit_acl)
        anchor = dict(row.acl_anchor or {})
        pending_review = bool(anchor.get("pending_review"))
    elif resource_type == "workspace":
        inherit_acl = None
    classification = None
    effective_classification = None
    parent_classification = None
    if resource_type == "database":
        database_row = await db.get(Database, int(resource_id))
        located = (
            await perm_service._locate_database(database_row.name)
            if database_row is not None
            else None
        )
        if located:
            classification = located[2]
            effective_classification = located[2]
    elif resource_type == "collection":
        info = await perm_service._collection_info_by_id(int(resource_id))
        if info:
            classification = info["own_classification"]
            effective_classification = info["classification"]
            parent_classification = info["database_classification"]
    elif resource_type == "document":
        info = await perm_service._document_info(resource_id)
        if info:
            classification = info["own_classification"]
            effective_classification = info["classification"]
            parent_classification = info["collection"]["classification"]
    elif resource_type == "chunk":
        doc_id, raw_chunk = resource_id.split(":", 1)
        info = await perm_service._chunk_info(doc_id, int(raw_chunk))
        if info:
            effective_classification = info["document"]["classification"]
    return {
        "resource_type": resource_type,
        "resource_id": resource_id,
        "tenant_id": tenant_id,
        "inherit_acl": inherit_acl,
        "acl_anchor": anchor,
        "pending_review": pending_review,
        "classification": classification,
        "effective_classification": effective_classification,
        "parent_classification": parent_classification,
        "can_read": True,
        "can_write": True,
        "can_manage": True,
    }


@route_authz.patch("/classification", summary="[Authz] 设置资源密级（强制 clearance/不得降级）")
async def set_classification(
    body: ClassificationIn,
    current_user: User = Depends(get_current_user),
    perm_service: PermissionService = Depends(get_permission_service),
):
    return await perm_service.set_resource_classification(
        current_user.id,
        body.resource_type,
        body.resource_id,
        body.classification,
    )


@route_authz.get("/pending-review", summary="[Authz] 重分块后待复核的分块（租户管理员）")
async def list_pending_review(
    document_id: str = Query(..., min_length=1, max_length=64),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
    perm_service: PermissionService = Depends(get_permission_service),
):
    info = await perm_service._document_info(document_id)
    if info is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    tenant_id = info["collection"]["tenant_id"]
    if tenant_id is None:
        if not is_admin(current_user):
            raise HTTPException(status_code=403, detail="仅租户管理员可复核")
    elif not await perm_service.has_tenant_capability(
        current_user.id, tenant_id, CAP_ACL_MANAGE
    ):
        raise HTTPException(status_code=403, detail="仅具备 ACL 管理能力的租户成员可复核待处理分块")
    try:
        doc_uuid = UUID(str(document_id))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="文档 ID 不合法") from exc
    rows = (
        await db.execute(
            select(DocumentChunk)
            .where(
                DocumentChunk.doc_id == doc_uuid,
                DocumentChunk.acl_anchor["pending_review"].astext == "true",
            )
            .order_by(DocumentChunk.id)
        )
    ).scalars().all()
    return [
        {
            "document_id": str(document_id),
            "chunk_id": int(row.id),
            "resource_id": PermissionService.chunk_resource_id(str(document_id), int(row.id)),
            "content": row.content,
            "enabled": bool(row.enabled),
            "inherit_acl": bool(row.inherit_acl),
            "acl_anchor": dict(row.acl_anchor or {}),
        }
        for row in rows
    ]


class RelationIn(BaseModel):
    resource_type: str = Field(..., pattern="^(database|collection|document|chunk|workspace)$")
    resource_id: str = Field(..., min_length=1, max_length=128)
    relation: str = Field(..., pattern="^(read|write|manage|owner)$")
    subject_type: str = Field(..., pattern="^(user|group)$")
    subject_id: str = Field(..., min_length=1, max_length=128)
    expires_at: Optional[datetime] = None


class InheritIn(BaseModel):
    resource_type: str = Field(..., pattern="^(collection|document|chunk)$")
    resource_id: str = Field(..., min_length=1, max_length=128)
    inherit_acl: bool


class ClassificationIn(BaseModel):
    resource_type: str = Field(..., pattern="^(database|collection|document)$")
    resource_id: str = Field(..., min_length=1, max_length=128)
    classification: str = Field(..., min_length=1, max_length=16)


async def _resolve_acl_target(
    db: AsyncSession,
    perm: PermissionService,
    user: User,
    resource_type: str,
    resource_id: str,
    *,
    permission: str = "manage",
) -> int | None:
    """校验调用方对资源的 manage 权限并返回其 tenant_id（供 grant/继承设置）。"""
    if resource_type == "database":
        try:
            db_id = int(resource_id)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="知识库 ID 不合法") from exc
        database = await db.get(Database, db_id)
        if database is None:
            raise HTTPException(status_code=404, detail="知识库不存在")
        if permission == "manage":
            await perm.require_manage_database(user.id, database.name)
        elif not await perm.can_read_database(user.id, database.name):
            raise HTTPException(status_code=403, detail="无权访问该知识库")
        located = await perm._locate_database(database.name)
        return int(located[1]) if located and located[1] is not None else None
    if resource_type == "collection":
        try:
            collection_id = int(resource_id)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="集合 ID 不合法") from exc
        info = await perm._collection_info_by_id(collection_id)
        if info is None:
            raise HTTPException(status_code=404, detail="集合不存在")
        if permission == "manage":
            await perm.require_manage_collection(user.id, info["collection_name"])
        elif not await perm.can_access_collection_by_id(user.id, collection_id):
            raise HTTPException(status_code=403, detail="无权访问该集合")
        return info["tenant_id"]
    if resource_type == "document":
        info = await perm._document_info(resource_id)
        if info is None:
            raise HTTPException(status_code=404, detail="文档不存在")
        if permission == "manage":
            await perm.require_manage_document(user.id, info["document_id"])
        elif not await perm.can_access_document(user.id, info["document_id"]):
            raise HTTPException(status_code=403, detail="无权访问该文档")
        return info["collection"]["tenant_id"]
    if resource_type == "chunk":
        if ":" not in resource_id:
            raise HTTPException(status_code=422, detail="分块资源 ID 需为 doc_id:chunk_id")
        doc_id, raw_chunk = resource_id.split(":", 1)
        try:
            chunk_id = int(raw_chunk)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="分块 ID 不合法") from exc
        info = await perm._chunk_info(doc_id, chunk_id)
        if info is None:
            raise HTTPException(status_code=404, detail="分块不存在")
        if permission == "manage":
            await perm.require_manage_chunk(user.id, doc_id, chunk_id)
        elif not await perm.can_access_chunk(user.id, doc_id, chunk_id):
            raise HTTPException(status_code=403, detail="无权访问该分块")
        return info["document"]["collection"]["tenant_id"]
    if resource_type == "workspace":
        from src.build.workspace_access import load_workspace  # noqa: PLC0415

        row = await load_workspace(
            db, user, resource_id, permission=permission or "manage"
        )
        return int(row.tenant_id) if row.tenant_id is not None else None
    raise HTTPException(status_code=422, detail=f"不支持的资源类型：{resource_type}")


@route_authz.get("/relations", summary="[Authz] 查看资源授权列表")
async def list_relations(
    resource_type: str = Query(..., pattern="^(database|collection|document|chunk|workspace)$"),
    resource_id: str = Query(..., min_length=1, max_length=128),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
    perm_service: PermissionService = Depends(get_permission_service),
    service: AuthzService = Depends(get_authz_service),
):
    tenant_id = await _resolve_acl_target(
        db, perm_service, current_user, resource_type, resource_id, permission="manage"
    )
    if tenant_id is None:
        raise HTTPException(status_code=409, detail="该资源未绑定租户，不支持资源 ACL")
    rows = await service.list_grants(tenant_id, resource_type, resource_id)
    return [service.serialize_relation(row) for row in rows]


@route_authz.post("/relations", summary="[Authz] 授予资源权限（需资源 manage 权限）")
async def create_relation(
    body: RelationIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
    perm_service: PermissionService = Depends(get_permission_service),
    service: AuthzService = Depends(get_authz_service),
):
    tenant_id = await _resolve_acl_target(
        db, perm_service, current_user, body.resource_type, body.resource_id
    )
    if tenant_id is None:
        raise HTTPException(status_code=409, detail="该资源未绑定租户，不支持资源 ACL")
    if body.resource_type == "workspace" and body.relation == "owner":
        # 普通 manage 不能把任何人（包括自己）提升为 owner；只有所有者本人可授予。
        from src.build.workspace_access import load_workspace  # noqa: PLC0415

        try:
            await load_workspace(db, current_user, body.resource_id, permission="owner")
        except HTTPException as exc:
            raise HTTPException(
                status_code=403, detail="仅工作区所有者可授予 owner 权限"
            ) from exc
    row = await service.grant(
        tenant_id=tenant_id,
        resource_type=body.resource_type,
        resource_id=body.resource_id,
        relation=body.relation,
        subject_type=body.subject_type,
        subject_id=body.subject_id,
        created_by=current_user.id,
        expires_at=body.expires_at,
    )
    return service.serialize_relation(row)


@route_authz.delete("/relations/{relation_id}", summary="[Authz] 撤销资源授权")
async def delete_relation(
    relation_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
    perm_service: PermissionService = Depends(get_permission_service),
    service: AuthzService = Depends(get_authz_service),
):
    try:
        rid = UUID(relation_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="授权不存在") from exc
    row = await db.get(AuthzRelation, rid)
    if row is None:
        raise HTTPException(status_code=404, detail="授权不存在")
    await _resolve_acl_target(
        db, perm_service, current_user, row.resource_type, row.resource_id
    )
    await service.revoke(
        tenant_id=row.tenant_id,
        resource_type=row.resource_type,
        resource_id=row.resource_id,
        relation=row.relation,
        subject_type=row.subject_type,
        subject_id=row.subject_id,
    )
    return {"ok": True}


@route_authz.patch("/inherit", summary="[Authz] 设置集合/文档/分块是否继承父级权限")
async def set_inherit_acl(
    body: InheritIn,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_relation_db),
    perm_service: PermissionService = Depends(get_permission_service),
    service: AuthzService = Depends(get_authz_service),
):
    if body.resource_type == "collection":
        try:
            cid = int(body.resource_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="集合 ID 不合法") from exc
        info = await perm_service._collection_info_by_id(cid)
        if info is None:
            raise HTTPException(status_code=404, detail="集合不存在")
        await perm_service.require_manage_collection(current_user.id, info["collection_name"])
        tenant_id = info["tenant_id"]
        row = await db.get(Collection, cid)
        row.inherit_acl = body.inherit_acl
    elif body.resource_type == "document":
        info = await perm_service._document_info(body.resource_id)
        if info is None:
            raise HTTPException(status_code=404, detail="文档不存在")
        await perm_service.require_manage_document(current_user.id, info["document_id"])
        tenant_id = info["collection"]["tenant_id"]
        row = await db.get(Document, UUID(info["document_id"]))
        row.inherit_acl = body.inherit_acl
    else:
        if ":" not in body.resource_id:
            raise HTTPException(status_code=422, detail="分块资源 ID 需为 doc_id:chunk_id")
        doc_id, raw_chunk = body.resource_id.split(":", 1)
        try:
            chunk_id = int(raw_chunk)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="分块 ID 不合法") from exc
        info = await perm_service._chunk_info(doc_id, chunk_id)
        if info is None:
            raise HTTPException(status_code=404, detail="分块不存在")
        await perm_service.require_manage_chunk(current_user.id, doc_id, chunk_id)
        tenant_id = info["document"]["collection"]["tenant_id"]
        row = (
            await db.execute(
                select(DocumentChunk).where(
                    DocumentChunk.doc_id == UUID(doc_id),
                    DocumentChunk.id == chunk_id,
                )
            )
        ).scalar_one()
        row.inherit_acl = body.inherit_acl
        row.acl_anchor = content_anchor(row.content or "")
    if tenant_id is not None:
        await service.bump_acl_epoch(tenant_id)
    await db.commit()
    return {
        "ok": True,
        "resource_type": body.resource_type,
        "resource_id": body.resource_id,
        "inherit_acl": body.inherit_acl,
    }
