"""租户工作区允许根策略：服务端共享根 ∩ 租户根策略 ∩ 用户托管命名空间。"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import PluginAudit, Tenant

from . import lock

MAX_TENANT_ROOTS = 20


def normalize_tenant_roots(raw: object) -> list[str] | None:
    """None = 继承服务端共享根；[] = 仅自己托管命名空间；否则必须落在服务端共享根内。"""
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise ValueError("allowed_roots 必须是路径数组或 null")
    if len(raw) > MAX_TENANT_ROOTS:
        raise ValueError(f"允许根最多 {MAX_TENANT_ROOTS} 个")
    shared = lock.server_shared_roots()
    managed = lock.projects_root().resolve(strict=False)
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("允许根里的每一项必须是非空绝对路径")
        candidate = Path(os.path.expanduser(item.strip()))
        if not candidate.is_absolute():
            raise ValueError(f"允许根必须是绝对路径（可用 ~ 开头）：{item}")
        resolved = candidate.resolve(strict=False)
        if resolved == managed or resolved.is_relative_to(managed):
            raise ValueError("托管项目根由系统按租户/用户命名空间自动管理，不能作为租户允许根")
        if not any(
            resolved == root or resolved.is_relative_to(root) for root in shared
        ):
            allowed = "、".join(str(root) for root in shared) or "（服务端未配置共享根）"
            raise ValueError(f"允许根不在服务端共享根白名单内：{item}。可用：{allowed}")
        if not resolved.exists() or not resolved.is_dir():
            raise ValueError(f"允许根目录不存在：{item}")
        text = str(resolved)
        if text not in out:
            out.append(text)
    return sorted(out)


async def tenant_allowed_roots(
    db: AsyncSession, tenant_id: int | None
) -> list[str] | None:
    if tenant_id is None:
        return None
    execute = getattr(db, "execute", None)
    if execute is None:
        return None
    result = await execute(
        select(Tenant.allowed_roots).where(Tenant.id == int(tenant_id))
    )
    if not hasattr(result, "scalar_one_or_none"):
        return None
    value = result.scalar_one_or_none()
    return list(value) if isinstance(value, (list, tuple)) else None


async def allowed_roots_for_user_tenant(
    db: AsyncSession, user_id: int, tenant_id: int | None
) -> list[Path]:
    tenant_roots = await tenant_allowed_roots(db, tenant_id)
    return lock.allowed_roots_for_user(
        user_id, tenant_id=tenant_id, tenant_roots=tenant_roots
    )


async def allowed_roots_for_db(db: AsyncSession, user) -> list[Path]:
    return await allowed_roots_for_user_tenant(
        db, user.id, getattr(user, "tenant_id", None)
    )


def policy_payload(tenant: Tenant) -> dict:
    allowed = (
        list(tenant.allowed_roots) if tenant.allowed_roots is not None else None
    )
    return {
        "tenant_id": int(tenant.id),
        "allowed_roots": allowed,
        "inherit_server_roots": allowed is None,
        "server_roots": [str(root) for root in lock.server_shared_roots()],
        "managed_root": str(lock.projects_root()),
        "max_roots": MAX_TENANT_ROOTS,
    }


async def set_tenant_policy(
    db: AsyncSession, tenant: Tenant, raw: object, actor
) -> dict:
    try:
        normalized = normalize_tenant_roots(raw)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    before = list(tenant.allowed_roots) if tenant.allowed_roots is not None else None
    tenant.allowed_roots = normalized
    db.add(
        PluginAudit(
            tenant_id=tenant.id,
            user_id=getattr(actor, "id", None),
            profile="tenant",
            action="tenant_root_policy",
            target=str(tenant.id),
            status="ok",
            detail={"before": before, "after": normalized},
        )
    )
    await db.execute(
        update(Tenant)
        .where(Tenant.id == tenant.id)
        .values(acl_epoch=func.coalesce(Tenant.acl_epoch, 0) + 1)
    )
    await db.commit()
    await db.refresh(tenant)
    return policy_payload(tenant)
