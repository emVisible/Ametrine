from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel, Field
from typing import Optional
from src.authz_policy import (
    CAP_MEMBERS_MANAGE,
    CAP_SETTINGS_MANAGE,
)
from src.build import root_policy
from src.middleware.tags import ControllerTag
from src.user.auth.service import get_admin_user, get_current_user, is_admin
from src.user.permissions.service import PermissionService, get_permission_service
from src.models import TenantRole
from .service import TenantService, get_tenant_service


async def _require_tenant_capability(
    tenant_id: int,
    current_user,
    perm_service: PermissionService,
    *capabilities: str,
) -> None:
    if is_admin(current_user):
        return
    for capability in capabilities:
        if await perm_service.has_tenant_capability(
            current_user.id, tenant_id, capability
        ):
            return
    raise HTTPException(
        status_code=403,
        detail="仅管理员或具备对应能力的租户成员可操作",
    )

# 租户是隔离边界，不是个人资源：建/删租户、增删成员都会改变别人能看到什么。
# 读只要登录（父路由 /relation 已挂 get_current_user），写在这里逐条收紧到管理员。
route_tenant = APIRouter(prefix="/tenant", tags=[ControllerTag.relation_db])


@route_tenant.post("/create", summary="创建Tenant", dependencies=[Depends(get_admin_user)])
async def create_tenant(
    name: str = Body(..., embed=True),
    service: TenantService = Depends(get_tenant_service),
):
    return await service.create_tenant(name=name)


@route_tenant.get("/all", summary="获取当前用户可见的 Tenant")
async def get_all_tenants(
    current_user=Depends(get_current_user),
    service: TenantService = Depends(get_tenant_service),
):
    return await service.get_all_tenants(viewer=current_user)


@route_tenant.get(
    "/overview",
    summary="租户×成员×知识库总览（一次请求）",
    dependencies=[Depends(get_admin_user)],
)
async def get_tenant_overview(service: TenantService = Depends(get_tenant_service)):
    return await service.get_overview()


@route_tenant.get("/{tenant_id}", summary="获取指定Tenant")
async def get_tenant(
    tenant_id: int,
    current_user=Depends(get_current_user),
    service: TenantService = Depends(get_tenant_service),
):
    visible = await service.visible_tenant_ids(current_user)
    if visible is not None and tenant_id not in visible:
        raise HTTPException(status_code=404, detail="Tenant not found")
    tenant = await service.get_tenant_by_id(tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    return tenant


@route_tenant.post("/search", summary="搜索Tenant")
async def search_tenant(
    value: str = Body(..., embed=True),
    current_user=Depends(get_current_user),
    service: TenantService = Depends(get_tenant_service),
):
    return await service.search_tenants(value, viewer=current_user)


@route_tenant.delete(
    "/{tenant_id}", summary="删除Tenant", dependencies=[Depends(get_admin_user)]
)
async def delete_tenant(
    tenant_id: int,
    service: TenantService = Depends(get_tenant_service),
):
    return await service.delete_tenant(tenant_id)


class RootPolicyIn(BaseModel):
    allowed_roots: Optional[list[str]] = None


class MemberUpdateIn(BaseModel):
    role: Optional[str] = None
    clearance: Optional[str] = None
    custom_role_id: Optional[int] = None


class TenantRoleIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    permissions: list[str] = Field(default_factory=list)


class TenantRoleUpdateIn(BaseModel):
    name: Optional[str] = None
    permissions: Optional[list[str]] = None


@route_tenant.get(
    "/{tenant_id}/root-policy", summary="获取租户工作区允许根策略"
)
async def get_root_policy(
    tenant_id: int,
    current_user=Depends(get_current_user),
    service: TenantService = Depends(get_tenant_service),
    perm_service: PermissionService = Depends(get_permission_service),
):
    await _require_tenant_capability(
        tenant_id, current_user, perm_service, CAP_SETTINGS_MANAGE
    )
    tenant = await service.get_tenant_by_id(tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    return root_policy.policy_payload(tenant)


@route_tenant.put(
    "/{tenant_id}/root-policy", summary="设置租户工作区允许根策略（服务端白名单内）"
)
async def set_root_policy(
    tenant_id: int,
    body: RootPolicyIn,
    current_user=Depends(get_current_user),
    service: TenantService = Depends(get_tenant_service),
    perm_service: PermissionService = Depends(get_permission_service),
):
    await _require_tenant_capability(
        tenant_id, current_user, perm_service, CAP_SETTINGS_MANAGE
    )
    tenant = await service.get_tenant_by_id(tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    return await root_policy.set_tenant_policy(
        service.relation_db, tenant, body.allowed_roots, current_user
    )


@route_tenant.get("/{tenant_id}/members", summary="获取租户成员")
async def get_members(
    tenant_id: int,
    current_user=Depends(get_current_user),
    service: TenantService = Depends(get_tenant_service),
    perm_service: PermissionService = Depends(get_permission_service),
):
    if not is_admin(current_user):
        await _require_tenant_capability(
            tenant_id, current_user, perm_service, CAP_MEMBERS_MANAGE
        )
    return await service.get_members(tenant_id, viewer=current_user)


@route_tenant.post("/{tenant_id}/members/{user_id}", summary="添加成员")
async def add_member(
    tenant_id: int,
    user_id: int,
    role: str = Body("member", embed=True),
    clearance: Optional[str] = Body(None, embed=True),
    custom_role_id: Optional[int] = Body(None, embed=True),
    current_user=Depends(get_current_user),
    service: TenantService = Depends(get_tenant_service),
    perm_service: PermissionService = Depends(get_permission_service),
):
    await _require_tenant_capability(
        tenant_id, current_user, perm_service, CAP_MEMBERS_MANAGE
    )
    return await service.add_member(
        tenant_id,
        user_id,
        role,
        clearance=clearance,
        custom_role_id=custom_role_id,
        actor=current_user,
    )


@route_tenant.patch("/{tenant_id}/members/{user_id}", summary="更新成员角色/密级许可")
async def update_member(
    tenant_id: int,
    user_id: int,
    body: MemberUpdateIn,
    current_user=Depends(get_current_user),
    service: TenantService = Depends(get_tenant_service),
    perm_service: PermissionService = Depends(get_permission_service),
):
    await _require_tenant_capability(
        tenant_id, current_user, perm_service, CAP_MEMBERS_MANAGE
    )
    changes = body.model_dump(exclude_unset=True)
    kwargs = {}
    if "role" in changes:
        kwargs["role"] = changes["role"]
    if "clearance" in changes:
        kwargs["clearance"] = changes["clearance"]
    if "custom_role_id" in changes:
        kwargs["custom_role_id"] = changes["custom_role_id"]
    return await service.update_member(
        tenant_id, user_id, actor=current_user, **kwargs
    )


@route_tenant.delete("/{tenant_id}/members/{user_id}", summary="移除成员")
async def remove_member(
    tenant_id: int,
    user_id: int,
    current_user=Depends(get_current_user),
    service: TenantService = Depends(get_tenant_service),
    perm_service: PermissionService = Depends(get_permission_service),
):
    await _require_tenant_capability(
        tenant_id, current_user, perm_service, CAP_MEMBERS_MANAGE
    )
    return await service.remove_member(tenant_id, user_id, actor=current_user)


@route_tenant.get("/{tenant_id}/roles", summary="租户角色列表（内置 + 自定义能力包）")
async def list_tenant_roles(
    tenant_id: int,
    current_user=Depends(get_current_user),
    service: TenantService = Depends(get_tenant_service),
    perm_service: PermissionService = Depends(get_permission_service),
):
    await _require_tenant_capability(
        tenant_id,
        current_user,
        perm_service,
        CAP_MEMBERS_MANAGE,
        CAP_SETTINGS_MANAGE,
    )
    return await service.list_tenant_roles(tenant_id)


@route_tenant.post("/{tenant_id}/roles", summary="创建租户自定义角色")
async def create_tenant_role(
    tenant_id: int,
    body: TenantRoleIn,
    current_user=Depends(get_current_user),
    service: TenantService = Depends(get_tenant_service),
    perm_service: PermissionService = Depends(get_permission_service),
):
    await _require_tenant_capability(
        tenant_id, current_user, perm_service, CAP_SETTINGS_MANAGE
    )
    return await service.create_tenant_role(
        tenant_id,
        body.name,
        body.permissions,
        created_by=current_user.id,
        actor=current_user,
    )


@route_tenant.patch("/{tenant_id}/roles/{role_id}", summary="更新租户自定义角色")
async def update_tenant_role(
    tenant_id: int,
    role_id: int,
    body: TenantRoleUpdateIn,
    current_user=Depends(get_current_user),
    service: TenantService = Depends(get_tenant_service),
    perm_service: PermissionService = Depends(get_permission_service),
):
    await _require_tenant_capability(
        tenant_id, current_user, perm_service, CAP_SETTINGS_MANAGE
    )
    row = await service.relation_db.get(TenantRole, role_id)
    if row is None or int(row.tenant_id) != int(tenant_id):
        raise HTTPException(status_code=404, detail="自定义角色不存在")
    changes = body.model_dump(exclude_unset=True)
    return await service.update_tenant_role(
        role_id,
        name=changes.get("name"),
        permissions=changes.get("permissions"),
        actor=current_user,
    )


@route_tenant.delete("/{tenant_id}/roles/{role_id}", summary="删除租户自定义角色")
async def delete_tenant_role(
    tenant_id: int,
    role_id: int,
    current_user=Depends(get_current_user),
    service: TenantService = Depends(get_tenant_service),
    perm_service: PermissionService = Depends(get_permission_service),
):
    await _require_tenant_capability(
        tenant_id, current_user, perm_service, CAP_SETTINGS_MANAGE
    )
    row = await service.relation_db.get(TenantRole, role_id)
    if row is None or int(row.tenant_id) != int(tenant_id):
        raise HTTPException(status_code=404, detail="自定义角色不存在")
    return await service.delete_tenant_role(role_id, actor=current_user)
