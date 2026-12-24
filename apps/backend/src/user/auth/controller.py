from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from src.client import get_redis
from src.client import get_relation_db
from src.config import access_token_expire_minutes
from src.middleware.logger import config_logger
from src.middleware.tags import ControllerTag
from src.authz_policy import policy_engine
from src.models import Tenant, TenantMember, TenantRole, User
from src.utils.security import hash as hash_password, verify
from ..quota import usage_snapshot
from ..service import UserService, get_user_service
from .service import (
    AuthService,
    apply_active_tenant,
    get_auth_service,
    get_current_user,
    permission_map,
    resolve_active_tenant_id,
)

route_auth = APIRouter(tags=[ControllerTag.auth])

# 「用户不存在」与「密码错」原先回两套 detail，等于给出一份用户名清单；
# 而且前者直接返回、后者要跑一次 bcrypt，时间差本身就又是判据。
# 现在两条分支共用同一句文案、同一量级的开销。
_INVALID_CREDENTIALS = "invalid credentials"

# 固定成本的占位哈希：用户名不存在时也要付一次 bcrypt 校验的开销，
# 否则「快返回」这件事就能被用来枚举用户名。
_NONEXISTENT_USER_HASH = hash_password("ametrine-timing-equalizer")

# 失败计数按 IP+账号 绑定（OWASP 的建议是绑定到账号，避免换 IP 就绕过；
# 只按 IP 又会因为共享出口 NAT 而误伤一整栋楼）。
_FAIL_KEY = "login_fail:{ip}:{account}"
_MAX_FAILURES = 10
_FAIL_WINDOW_SECONDS = 900


def _fail_key(request: Request, account: str) -> str:
    client_ip = request.client.host if request.client else "unknown"
    return _FAIL_KEY.format(ip=client_ip, account=account.strip().lower())


@route_auth.post(
    "/auth",
    response_class=JSONResponse,
)
async def login(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
    user_service: UserService = Depends(get_user_service),
    auth_service: AuthService = Depends(get_auth_service),
    redis_client=Depends(get_redis),
):
    key = _fail_key(request, form_data.username)
    try:
        failures = int(redis_client.get(key) or 0)
    except (TypeError, ValueError):
        # 计数器坏了就当作没有失败，别让一次 Redis 抖动把登录口焊死
        failures = 0
        config_logger.warning("login failure counter unreadable for %s", key)
    if failures >= _MAX_FAILURES:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="失败次数过多，请稍后再试",
        )

    async def _record_failure():
        try:
            count = redis_client.incr(key)
            if count == 1:
                redis_client.expire(key, _FAIL_WINDOW_SECONDS)
        except Exception as exc:  # noqa: BLE001
            config_logger.warning("login failure counter write failed: %s", exc)

    user = await user_service.get_user_by_account(username=form_data.username)
    if not user:
        # 仍然验一次（对占位哈希），两条分支的耗时与响应体都对齐
        verify(form_data.password, _NONEXISTENT_USER_HASH)
        await _record_failure()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail=_INVALID_CREDENTIALS
        )
    if not auth_service.authenticate(user, form_data.password):
        await _record_failure()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=_INVALID_CREDENTIALS,
        )
    redis_client.delete(key)
    # 停用判断放在口令验对**之后**：一个不知道自己密码的人不该通过这条报错得知账号存在，
    # 而验对口令的人本来就持有该账号的凭证，这时「已停用」是有用信息而不是枚举面。
    if user.is_active is False:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="账号已停用，请联系管理员"
        )
    access_token_expires = timedelta(minutes=access_token_expire_minutes)
    active_tenant = await resolve_active_tenant_id(auth_service.client, user)
    claims = {"sub": str(user.id), "tv": user.token_version}
    if active_tenant is not None:
        claims["tid"] = int(active_tenant)
    # `tv` 是会话代号（见 models.User.token_version）：不带它就没有「单独吊销某人」的手段。
    # `tid` 是活动租户：会话切换只换声明，不把成员事实塞回 user.tenant_id 列。
    access_token = auth_service.create_access_token(
        claims,
        expires_delta=access_token_expires,
    )
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "tenant_id": active_tenant,
    }


@route_auth.get("/current")
async def current_user(
    current_user=Depends(get_current_user),
    quota_db: AsyncSession = Depends(get_relation_db),
):
    # daily_token_used 以前直接回 ORM 上那个从不被写的列，所以永远是 0。
    # 现在回派生值，并带上 monthly 与两个 unlimited 标志 ——
    # 设置页要据此决定画进度条还是写「无限制」，不该自己再判一次 limit<=0。
    tenant = (await quota_db.get(Tenant, current_user.tenant_id)
              if current_user.tenant_id else None)
    from src.inference import bindings as inference_bindings

    snap = inference_bindings.snapshot()
    tenant_roles: dict[int, str] = {}
    tenant_capabilities: dict[int, list[str]] = {}
    for tid, role, extra in (
        await quota_db.execute(
            select(
                TenantMember.tenant_id,
                TenantMember.role,
                TenantRole.permissions,
            )
            .outerjoin(TenantRole, TenantRole.id == TenantMember.custom_role_id)
            .where(TenantMember.user_id == current_user.id)
        )
    ).all():
        tenant_roles[int(tid)] = role
        tenant_capabilities[int(tid)] = sorted(
            policy_engine.capabilities_for(role, extra)
        )
    return {
        "id": current_user.id,
        "name": current_user.name,
        "email": current_user.email,
        "tenant_id": current_user.tenant_id,
        "active_tenant_id": current_user.tenant_id,
        "personal_tenant_id": current_user.personal_tenant_id,
        "tenant_mode": tenant.mode if tenant else None,
        "tenant_roles": tenant_roles,
        "tenant_capabilities": tenant_capabilities,
        "permissions": permission_map(current_user.role_id),
        # 前端新对话的 KB/记忆默认值来自用户自己的 preferences，随 /current 一次带回，少一次请求。
        "preferences": current_user.preferences or {},
        # 聊天页顶部要显示「本地 / 远端」标识：直接带上当前模式与角色模型摘要（同步快照，零 IO）。
        "inference_mode": snap.get("mode", "local"),
        "inference_models": {
            item["role"]: {
                "model": item.get("model_uid", ""),
                "provider_name": item.get("provider_name", ""),
                "provider_kind": item.get("provider_kind", ""),
            }
            for item in (snap.get("roles") or [])
        },
        **(await usage_snapshot(quota_db, current_user)),
    }


class SwitchTenantIn(BaseModel):
    tenant_id: int = Field(..., ge=1)


@route_auth.get("/tenants", summary="[Auth] 我加入的租户与角色（租户切换）")
async def list_my_tenants(
    current_user=Depends(get_current_user),
    relation_db: AsyncSession = Depends(get_relation_db),
):
    rows = (
        await relation_db.execute(
            select(TenantMember, Tenant, TenantRole.permissions)
            .join(Tenant, Tenant.id == TenantMember.tenant_id)
            .outerjoin(TenantRole, TenantRole.id == TenantMember.custom_role_id)
            .where(TenantMember.user_id == current_user.id)
            .order_by(Tenant.name)
        )
    ).all()
    return [
        {
            "id": int(tenant.id),
            "name": tenant.name,
            "mode": tenant.mode,
            "role": member.role,
            "clearance": member.clearance or "internal",
            "custom_role_id": member.custom_role_id,
            "capabilities": sorted(
                policy_engine.capabilities_for(member.role, extra)
            ),
            "is_active": int(tenant.id) == int(current_user.tenant_id)
            if current_user.tenant_id is not None
            else False,
        }
        for member, tenant, extra in rows
    ]


@route_auth.post("/switch-tenant", summary="[Auth] 切换活动租户并签发新会话令牌")
async def switch_tenant(
    body: SwitchTenantIn,
    current_user=Depends(get_current_user),
    relation_db: AsyncSession = Depends(get_relation_db),
    auth_service: AuthService = Depends(get_auth_service),
):
    member = (
        await relation_db.execute(
            select(TenantMember).where(
                TenantMember.user_id == current_user.id,
                TenantMember.tenant_id == body.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if member is None:
        raise HTTPException(status_code=403, detail="你不是该租户的成员")
    tenant = await relation_db.get(Tenant, body.tenant_id)
    if tenant is None:
        raise HTTPException(status_code=404, detail="租户不存在")
    # 活动租户只写进当前会话声明与新令牌 tid；不把成员关系或默认租户写回用户表。
    apply_active_tenant(current_user, body.tenant_id)
    token = auth_service.create_access_token(
        {
            "sub": str(current_user.id),
            "tv": current_user.token_version,
            "tid": int(body.tenant_id),
        },
        expires_delta=timedelta(minutes=access_token_expire_minutes),
    )
    return {
        "access_token": token,
        "token_type": "bearer",
        "tenant_id": int(tenant.id),
        "tenant_name": tenant.name,
        "tenant_mode": tenant.mode,
    }
