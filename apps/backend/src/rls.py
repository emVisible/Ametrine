"""PostgreSQL RLS 运行态上下文：请求级租户 ContextVar + 每事务 set_config + 显式系统 bypass。

RLS 策略只认连接事务内的 `app.tenant_id` / `app.bypass_tenant_rls`（见迁移
`t6c7d8e9f0a1`）。应用连接切到受限角色后：
- 用户请求在 `get_current_user` / 委托令牌绑定 / 移动鉴权处激活当前租户；
- 每个事务开始（ORM Session `after_begin`）自动把当前租户写入事务局部 GUC；
- 后台跨租户系统任务用 `rls_bypass()` 显式声明，不静默放宽；
- 中间件在每个 ASGI 请求边界重置上下文，避免任务间串租户。
"""

from __future__ import annotations

from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar, Token
from typing import Any, AsyncIterator, Iterator

from sqlalchemy import event, text
from sqlalchemy.orm import Session

_tenant: ContextVar[int | None] = ContextVar("ametrine_rls_tenant", default=None)
_bypass: ContextVar[bool] = ContextVar("ametrine_rls_bypass", default=False)
_installed = False

_SETTINGS_SQL = text(
    "SELECT set_config('app.tenant_id', :tid, true), "
    "set_config('app.bypass_tenant_rls', :bp, true)"
)


def current_rls_context() -> tuple[int | None, bool]:
    return _tenant.get(), bool(_bypass.get())


def _settings_payload(tenant_id: int | None, bypass: bool) -> dict[str, str]:
    return {
        "tid": "" if tenant_id is None else str(int(tenant_id)),
        "bp": "on" if bypass else "off",
    }


def set_rls_context(
    tenant_id: int | None, *, bypass: bool = False
) -> tuple[Token, Token]:
    return (
        _tenant.set(int(tenant_id) if tenant_id is not None else None),
        _bypass.set(bool(bypass)),
    )


def restore_rls_context(tokens: tuple[Token, Token] | None) -> None:
    if tokens is None:
        _tenant.set(None)
        _bypass.set(False)
        return
    tenant_token, bypass_token = tokens
    _tenant.reset(tenant_token)
    _bypass.reset(bypass_token)


def reset_rls_context() -> tuple[Token, Token]:
    """请求入口重置当前任务上下文，返回用于结束恢复的 token。"""
    return set_rls_context(None, bypass=False)


async def apply_rls_context_to_db(
    db: Any, tenant_id: int | None, *, bypass: bool = False
) -> None:
    """把上下文写入当前事务（SET LOCAL）；无活动事务时开启一个当前事务。"""
    execute = getattr(db, "execute", None)
    if not callable(execute):
        return
    await execute(_SETTINGS_SQL, _settings_payload(tenant_id, bypass))


async def activate_rls_tenant(
    db: Any, tenant_id: int | None, *, bypass: bool = False
) -> None:
    """设置当前任务 RLS 上下文，并立即同步到已有事务。"""
    set_rls_context(tenant_id, bypass=bypass)
    await apply_rls_context_to_db(db, tenant_id, bypass=bypass)


@asynccontextmanager
async def rls_scope(
    db: Any | None = None,
    tenant_id: int | None = None,
    *,
    bypass: bool = False,
) -> AsyncIterator[None]:
    """显式作用域：进入设置上下文并同步已有事务，退出恢复原上下文。"""
    tokens = set_rls_context(tenant_id, bypass=bypass)
    try:
        if db is not None:
            await apply_rls_context_to_db(db, tenant_id, bypass=bypass)
        yield
    finally:
        restore_rls_context(tokens)


@contextmanager
def rls_bypass() -> Iterator[None]:
    """仅供系统后台/运维脚本显式跨租户访问；请求路径禁止静默使用。"""
    tokens = set_rls_context(None, bypass=True)
    try:
        yield
    finally:
        restore_rls_context(tokens)


@event.listens_for(Session, "after_begin")
def _apply_rls_on_transaction_begin(
    session: Session, transaction: Any, connection: Any
) -> None:
    tenant_id, bypass = current_rls_context()
    connection.execute(_SETTINGS_SQL, _settings_payload(tenant_id, bypass))


def install_rls_listeners() -> None:
    """在 Session 类上注册一次事务上下文注入（幂等）。"""
    global _installed
    if _installed:
        return
    if not event.contains(Session, "after_begin", _apply_rls_on_transaction_begin):
        event.listen(Session, "after_begin", _apply_rls_on_transaction_begin)
    _installed = True


class RLSContextMiddleware:
    """ASGI 请求边界隔离：进入时重置、结束恢复，避免连接任务上下文残留。"""

    def __init__(self, app: Any):
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        tokens = reset_rls_context()
        try:
            await self.app(scope, receive, send)
        finally:
            restore_rls_context(tokens)
