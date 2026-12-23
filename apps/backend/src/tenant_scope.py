"""租户作用域与缓存/RLS 上下文辅助（单点口径）。"""

from __future__ import annotations

from sqlalchemy import select, text

from src.models import Tenant


async def acl_epoch_for_tenant(db, tenant_id: int | None) -> int:
    if tenant_id is None:
        return 0
    value = await db.scalar(
        select(Tenant.acl_epoch).where(Tenant.id == int(tenant_id))
    )
    return int(value or 0)


async def acl_epoch_for_user(db, user) -> int:
    tenant_id = getattr(user, "tenant_id", None)
    if tenant_id is None:
        return 0
    return await acl_epoch_for_tenant(db, int(tenant_id))


async def current_scope(db, user) -> tuple[int | None, int]:
    """返回缓存键应绑定的 (tenant_id, acl_epoch)。"""
    tenant_id = getattr(user, "tenant_id", None)
    return (
        int(tenant_id) if tenant_id is not None else None,
        await acl_epoch_for_user(db, user),
    )


def scoped_cache_key(
    prefix: str,
    *,
    user_id: int,
    tenant_id: int | None,
    acl_epoch: int,
    suffix: str,
) -> str:
    return (
        f"{prefix}:t{tenant_id if tenant_id is not None else '-'}:"
        f"e{int(acl_epoch)}:u{int(user_id)}:{suffix}"
    )


async def bind_rls_context(
    db,
    tenant_id: int | None,
    *,
    bypass: bool = False,
    local: bool = False,
) -> None:
    """为 RLS 试点表设置会话变量（app.tenant_id / app.bypass_tenant_rls）。

    local=True 时只在当前事务有效；非 superuser/非 bypassrls 的应用角色连接
    在启用 RLS 试点表上必须绑定当前租户上下文。
    """
    is_local = "true" if local else "false"
    await db.execute(
        text(
            f"SELECT set_config('app.tenant_id', :tid, {is_local}), "
            f"set_config('app.bypass_tenant_rls', :bp, {is_local})"
        ),
        {"tid": "" if tenant_id is None else str(int(tenant_id)), "bp": "on" if bypass else "off"},
    )
