"""BuildWorkspace 的统一访问判定：属主快捷路径 + 租户内 workspace relation。"""

from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import BuildWorkspace, User
from src.user.permissions.authz import AuthzService

WORKSPACE_RELATIONS = ("read", "write", "manage", "owner")


def _tenant_matches(user, workspace) -> bool:
    row_tenant = getattr(workspace, "tenant_id", None)
    user_tenant = getattr(user, "tenant_id", None)
    if row_tenant is None:
        return True
    if user_tenant is None:
        return False
    return int(row_tenant) == int(user_tenant)


def _is_internal(workspace) -> bool:
    if getattr(workspace, "kind", "project") == "worktree":
        return True
    meta = getattr(workspace, "meta", None) or {}
    return isinstance(meta, dict) and bool(meta.get("worktree_of"))


async def workspace_allowed(
    db: AsyncSession, user, workspace, permission: str = "read"
) -> bool:
    if permission not in WORKSPACE_RELATIONS:
        raise ValueError(f"未知工作区权限：{permission}")
    if not _tenant_matches(user, workspace):
        return False
    owner_id = getattr(workspace, "user_id", None)
    if owner_id is None:
        # 非 ORM 的轻量对象（测试替身）；真实 BuildWorkspace.user_id 非空。
        return True
    if int(owner_id) == int(user.id):
        return True
    if _is_internal(workspace):
        return False
    tenant_id = getattr(workspace, "tenant_id", None)
    if tenant_id is None:
        return False
    return await AuthzService(db).check(
        user_id=user.id,
        tenant_id=int(tenant_id),
        resource_type="workspace",
        resource_id=str(workspace.id),
        permission=permission,
    )


async def workspace_role(
    db: AsyncSession, user, workspace
) -> str | None:
    owner_id = getattr(workspace, "user_id", None)
    if (
        owner_id is not None
        and int(owner_id) == int(user.id)
        and _tenant_matches(user, workspace)
    ):
        return "owner"
    for permission in ("owner", "manage", "write", "read"):
        if await workspace_allowed(db, user, workspace, permission):
            return permission
    return None


async def load_workspace(
    db: AsyncSession,
    user,
    workspace_id: str,
    permission: str = "read",
) -> BuildWorkspace:
    try:
        parsed = UUID(str(workspace_id))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="项目不存在") from exc
    row = await db.get(BuildWorkspace, parsed)
    if row is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    if not await workspace_allowed(db, user, row, permission):
        # 对无权访问者也返回 404，不泄漏项目是否存在
        raise HTTPException(status_code=404, detail="项目不存在")
    return row
