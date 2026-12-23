from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel
from typing import Optional
from src.build import root_policy
from src.middleware.tags import ControllerTag
from src.user.auth.service import get_admin_user, get_current_user, is_admin
from src.user.permissions.service import PermissionService, get_permission_service
from .service import TenantService, get_tenant_service


async def _require_tenant_manager(
    tenant_id: int,
    current_user,
    perm_service: PermissionService,
) -> None:
    if is_admin(current_user):
        return
    if not await perm_service.is_tenant_admin(current_user.id, tenant_id):
        raise HTTPException(status_code=403, detail="仅管理员或该租户所有者/管理员可操作")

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


@route_tenant.get(
    "/{tenant_id}/root-policy", summary="获取租户工作区允许根策略"
)
async def get_root_policy(
    tenant_id: int,
    current_user=Depends(get_current_user),
    service: TenantService = Depends(get_tenant_service),
    perm_service: PermissionService = Depends(get_permission_service),
):
    await _require_tenant_manager(tenant_id, current_user, perm_service)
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
    await _require_tenant_manager(tenant_id, current_user, perm_service)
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
):
    return await service.get_members(tenant_id, viewer=current_user)


@route_tenant.post("/{tenant_id}/members/{user_id}", summary="添加成员")
async def add_member(
    tenant_id: int,
    user_id: int,
    role: str = Body("member", embed=True),
    current_user=Depends(get_current_user),
    service: TenantService = Depends(get_tenant_service),
    perm_service: PermissionService = Depends(get_permission_service),
):
    await _require_tenant_manager(tenant_id, current_user, perm_service)
    return await service.add_member(tenant_id, user_id, role)


@route_tenant.delete("/{tenant_id}/members/{user_id}", summary="移除成员")
async def remove_member(
    tenant_id: int,
    user_id: int,
    current_user=Depends(get_current_user),
    service: TenantService = Depends(get_tenant_service),
    perm_service: PermissionService = Depends(get_permission_service),
):
    await _require_tenant_manager(tenant_id, current_user, perm_service)
    return await service.remove_member(tenant_id, user_id)
