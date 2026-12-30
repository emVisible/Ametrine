"""统一能力令牌：签名短期令牌 + 可吊销账本（jti / act / audience / scope / acl_epoch）。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable
from uuid import uuid4

from fastapi import HTTPException, status
from jose import JWTError, jwt
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import algorithm, secret_key
from src.models import (
    CapabilityGrant,
    Device,
    PluginAudit,
    Tenant,
    TenantMember,
    User,
)
from src.tenant_scope import acl_epoch_for_tenant
from src.user.auth.service import apply_active_tenant

CAP_TOKEN_PREFIX = "cap_"
CAP_JWT_TYP = "capability"
MAX_CAPABILITY_TTL_SECONDS = 24 * 60 * 60
DEFAULT_CAPABILITY_TTL_SECONDS = 60 * 60
MAX_ACT_DEPTH = 16
MAX_PARENT_DEPTH = 8

RUNTIME_BASE_SCOPES = (
    "build:gateway",
    "build:tools",
    "build:stream",
    "build:context",
    "build:git",
    "build:jobs",
)
PA_AGENT_SCOPE = "pa:agent"
BUILD_PROJECT_SCOPE = "build:project"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def normalize_scopes(scopes: Iterable[str] | None) -> tuple[str, ...]:
    out: list[str] = []
    for raw in scopes or ():
        if not isinstance(raw, str):
            raise HTTPException(status_code=422, detail="scope 必须是字符串")
        text = raw.strip()
        if not text or len(text) > 80 or " " in text:
            raise HTTPException(status_code=422, detail=f"scope 不合法：{raw!r}")
        if text not in out:
            out.append(text)
    if not out:
        raise HTTPException(status_code=422, detail="scopes 至少需要一项")
    return tuple(out)


def scope_allowed(granted: Iterable[str], needed: str) -> bool:
    for scope in granted:
        if scope == "*" or scope == needed:
            return True
        if scope.endswith("*") and needed.startswith(scope[:-1]):
            return True
    return False


def scopes_cover(parent_scopes: Iterable[str], child_scopes: Iterable[str]) -> bool:
    parent = tuple(parent_scopes)
    return all(scope_allowed(parent, item) for item in child_scopes)


def act_has_agent(
    act: Iterable[dict] | None, tenant_id: int | None, agent_id: str
) -> bool:
    """动作边界：act 必须同时声明目标 agent 与当前实例租户。"""
    entries = [item for item in (act or []) if isinstance(item, dict)]
    agent_ok = any(
        str(item.get("type")) == "agent" and str(item.get("id")) == str(agent_id)
        for item in entries
    )
    instance_ok = tenant_id is not None and any(
        str(item.get("type")) == "instance"
        and str(item.get("id")) == str(tenant_id)
        for item in entries
    )
    return bool(agent_ok and instance_ok)


def normalize_act(act: Iterable[dict] | None) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for item in act or ():
        if not isinstance(item, dict):
            raise HTTPException(status_code=422, detail="act 委托链条目必须是对象")
        kind = str(item.get("type") or "").strip()
        ident = str(item.get("id") or "").strip()
        if not kind or not ident or len(kind) > 32 or len(ident) > 128:
            raise HTTPException(status_code=422, detail="act 委托链条目需要 type 与 id")
        out.append({"type": kind, "id": ident})
        if len(out) > MAX_ACT_DEPTH:
            raise HTTPException(status_code=422, detail="act 委托链过长")
    return out


def encode_capability_token(claims: dict[str, Any]) -> str:
    encoded = jwt.encode(claims, secret_key, algorithm=algorithm)
    return f"{CAP_TOKEN_PREFIX}{encoded}"


def decode_capability_token(token: str) -> dict[str, Any]:
    if not token or not token.startswith(CAP_TOKEN_PREFIX):
        raise HTTPException(status_code=401, detail="能力令牌格式无效")
    raw = token[len(CAP_TOKEN_PREFIX) :]
    try:
        payload = jwt.decode(
            raw,
            key=secret_key,
            algorithms=[algorithm],
            # aud 是能力令牌自己的受众声明（build.runtime/pa 等），不是通用 OAuth audience；由 verify() 精确校验。
            options={"verify_aud": False},
        )
    except JWTError as exc:
        raise HTTPException(status_code=401, detail="能力令牌无效或已过期") from exc
    if payload.get("typ") != CAP_JWT_TYP or not payload.get("jti"):
        raise HTTPException(status_code=401, detail="能力令牌声明不合法")
    return payload


@dataclass
class CapabilityContext:
    user: User
    jti: str
    user_id: int
    tenant_id: int | None
    device_id: str | None
    workspace_id: str | None
    session_id: str | None
    parent_jti: str | None
    audience: str
    scopes: tuple[str, ...]
    act: tuple[dict[str, str], ...]
    acl_epoch: int
    expires_at: datetime
    grant: CapabilityGrant

    def bind_active_tenant(self) -> None:
        if self.tenant_id is not None:
            apply_active_tenant(self.user, int(self.tenant_id))


@dataclass
class IssuedCapability:
    token: str
    jti: str
    expires_at: datetime
    grant: CapabilityGrant
    context: CapabilityContext


class CapabilityService:
    def __init__(self, db: AsyncSession):
        self.db = db

    def _audit(
        self,
        *,
        user_id: int | None,
        tenant_id: int | None,
        action: str,
        target: str,
        status_text: str = "ok",
        detail: dict[str, Any] | None = None,
    ) -> None:
        self.db.add(
            PluginAudit(
                tenant_id=tenant_id,
                user_id=user_id,
                profile="capability",
                action=action,
                target=target[:255],
                status=status_text,
                detail=detail or {},
            )
        )

    async def _tenant_membership_ok(self, user: User, tenant_id: int) -> bool:
        tenant = await self.db.get(Tenant, int(tenant_id))
        if tenant is None:
            return False
        member = (
            await self.db.execute(
                select(TenantMember.id).where(
                    TenantMember.user_id == user.id,
                    TenantMember.tenant_id == int(tenant_id),
                )
            )
        ).scalar_one_or_none()
        return member is not None

    async def _load_parent_chain(self, parent_jti: str, user_id: int) -> list[CapabilityGrant]:
        chain: list[CapabilityGrant] = []
        seen: set[str] = set()
        current = parent_jti
        now = _now()
        while current:
            if current in seen or len(chain) >= MAX_PARENT_DEPTH:
                raise HTTPException(status_code=401, detail="能力令牌委托链无效")
            seen.add(current)
            row = await self.db.get(CapabilityGrant, current)
            if row is None or row.user_id != user_id:
                raise HTTPException(status_code=401, detail="能力令牌委托链无效")
            if row.revoked_at is not None or _aware(row.expires_at) <= now:
                raise HTTPException(status_code=401, detail="能力令牌委托链已失效")
            chain.append(row)
            current = row.parent_jti
        return chain

    def _token_claims(
        self,
        *,
        jti: str,
        user: User,
        tenant_id: int | None,
        device_id: str | None,
        workspace_id: str | None,
        session_id: str | None,
        parent_jti: str | None,
        audience: str,
        scopes: tuple[str, ...],
        act: list[dict[str, str]],
        acl_epoch: int,
        issued_at: datetime,
        expires_at: datetime,
    ) -> dict[str, Any]:
        return {
            "typ": CAP_JWT_TYP,
            "jti": jti,
            "sub": str(user.id),
            "tid": tenant_id,
            "dev": device_id,
            "wid": workspace_id,
            "sid": session_id,
            "pjti": parent_jti,
            "aud": audience,
            "scope": list(scopes),
            "act": act,
            "acl_epoch": int(acl_epoch),
            "utv": int(user.token_version or 0),
            "iat": int(issued_at.timestamp()),
            "exp": int(expires_at.timestamp()),
        }

    async def issue(
        self,
        *,
        user: User,
        tenant_id: int | None,
        scopes: Iterable[str],
        audience: str,
        ttl_seconds: int = DEFAULT_CAPABILITY_TTL_SECONDS,
        device_id: str | None = None,
        workspace_id: str | None = None,
        session_id: str | None = None,
        parent_jti: str | None = None,
        act: Iterable[dict] | None = None,
        created_by: int | None = None,
        meta: dict[str, Any] | None = None,
    ) -> IssuedCapability:
        if user is None or user.is_active is False:
            raise HTTPException(status_code=403, detail="账号不可用")
        audience_text = (audience or "").strip()
        if not audience_text or len(audience_text) > 128:
            raise HTTPException(status_code=422, detail="audience 不能为空且不超过 128 字")
        if ttl_seconds < 1 or ttl_seconds > MAX_CAPABILITY_TTL_SECONDS:
            raise HTTPException(
                status_code=422,
                detail=f"ttl_seconds 必须在 1..{MAX_CAPABILITY_TTL_SECONDS} 之间",
            )
        scope_tuple = normalize_scopes(scopes)
        now = _now()
        expires_at = now + timedelta(seconds=int(ttl_seconds))
        act_chain = normalize_act(act)
        parent: CapabilityGrant | None = None
        if parent_jti:
            chain = await self._load_parent_chain(parent_jti, user.id)
            parent = chain[0]
            if parent.tenant_id != tenant_id:
                raise HTTPException(status_code=403, detail="委托令牌租户与父令牌不一致")
            if parent.device_id is not None:
                if device_id is not None and str(parent.device_id) != str(device_id):
                    raise HTTPException(status_code=403, detail="委托令牌设备与父令牌不一致")
                device_id = str(parent.device_id)
            if not scopes_cover(parent.scopes or [], scope_tuple):
                raise HTTPException(status_code=403, detail="委托令牌 scope 超出父令牌范围")
            parent_exp = _aware(parent.expires_at)
            if parent_exp is not None and expires_at > parent_exp:
                expires_at = parent_exp
            prev_act = [dict(item) for item in (parent.act or []) if isinstance(item, dict)]
            act_chain = prev_act + act_chain

        device: Device | None = None
        device_key_version: int | None = None
        if device_id is not None:
            try:
                from uuid import UUID

                device_uuid = UUID(str(device_id))
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=404, detail="设备不存在") from exc
            device = await self.db.get(Device, device_uuid)
            if (
                device is None
                or int(device.user_id) != int(user.id)
                or device.status != "active"
                or device.revoked_at is not None
            ):
                raise HTTPException(status_code=404, detail="设备不存在或已撤销")
            device_id = str(device.id)
            device_key_version = int(device.key_version or 0)

        acl_epoch = 0
        if tenant_id is not None:
            if not await self._tenant_membership_ok(user, int(tenant_id)):
                raise HTTPException(status_code=403, detail="不是该租户的有效成员")
            acl_epoch = await acl_epoch_for_tenant(self.db, int(tenant_id))
            tenant_id = int(tenant_id)
        if workspace_id is not None:
            workspace_id = str(workspace_id)
        if session_id is not None:
            session_id = str(session_id)

        jti = str(uuid4())
        claims = self._token_claims(
            jti=jti,
            user=user,
            tenant_id=tenant_id,
            device_id=device_id,
            workspace_id=workspace_id,
            session_id=session_id,
            parent_jti=parent_jti,
            audience=audience_text,
            scopes=scope_tuple,
            act=act_chain,
            acl_epoch=acl_epoch,
            issued_at=now,
            expires_at=expires_at,
        )
        token = encode_capability_token(claims)
        row = CapabilityGrant(
            jti=jti,
            user_id=user.id,
            tenant_id=tenant_id,
            device_id=device.id if device is not None else None,
            workspace_id=workspace_id,
            session_id=session_id,
            parent_jti=parent_jti,
            audience=audience_text,
            scopes=list(scope_tuple),
            act=act_chain,
            acl_epoch=acl_epoch,
            user_token_version=int(user.token_version or 0),
            device_key_version=device_key_version,
            issued_at=now,
            expires_at=expires_at,
            created_by=created_by if created_by is not None else user.id,
            meta=dict(meta or {}),
        )
        self.db.add(row)
        self._audit(
            user_id=user.id,
            tenant_id=tenant_id,
            action="issue",
            target=jti,
            detail={
                "audience": audience_text,
                "scopes": list(scope_tuple),
                "device_id": device_id,
                "session_id": session_id,
                "parent_jti": parent_jti,
                "expires_at": expires_at.isoformat(),
                "act": act_chain,
            },
        )
        await self.db.commit()
        await self.db.refresh(row)
        ctx = CapabilityContext(
            user=user,
            jti=jti,
            user_id=user.id,
            tenant_id=tenant_id,
            device_id=device_id,
            workspace_id=workspace_id,
            session_id=session_id,
            parent_jti=parent_jti,
            audience=audience_text,
            scopes=scope_tuple,
            act=tuple(act_chain),
            acl_epoch=acl_epoch,
            expires_at=expires_at,
            grant=row,
        )
        return IssuedCapability(
            token=token, jti=jti, expires_at=expires_at, grant=row, context=ctx
        )

    async def verify(
        self,
        token: str,
        *,
        audience: str,
        required_scopes: Iterable[str] = (),
        required_session_id: str | None = None,
        required_device_id: str | None = None,
        check_acl_epoch: bool = True,
        required_agent_id: str | None = None,
    ) -> CapabilityContext:
        payload = decode_capability_token(token)
        jti = str(payload.get("jti"))
        grant = await self.db.get(CapabilityGrant, jti)
        if grant is None:
            raise HTTPException(status_code=401, detail="能力令牌不存在")
        now = _now()
        if grant.revoked_at is not None:
            raise HTTPException(status_code=401, detail="能力令牌已撤销")
        expires_at = _aware(grant.expires_at)
        if expires_at is not None and expires_at <= now:
            raise HTTPException(status_code=401, detail="能力令牌已过期")
        # 签名声明必须与账本一致，防止把旧签名替换到其它 jti/范围
        if str(payload.get("sub")) != str(grant.user_id):
            raise HTTPException(status_code=401, detail="能力令牌声明不合法")
        if payload.get("tid") != grant.tenant_id:
            raise HTTPException(status_code=401, detail="能力令牌声明不合法")
        if str(payload.get("dev") or "") != str(grant.device_id or ""):
            raise HTTPException(status_code=401, detail="能力令牌声明不合法")
        if payload.get("sid") != grant.session_id:
            raise HTTPException(status_code=401, detail="能力令牌声明不合法")
        if payload.get("pjti") != grant.parent_jti:
            raise HTTPException(status_code=401, detail="能力令牌声明不合法")
        if str(payload.get("aud") or "") != str(grant.audience):
            raise HTTPException(status_code=401, detail="能力令牌声明不合法")
        claims_scope = payload.get("scope") or []
        if list(claims_scope) != list(grant.scopes or []):
            raise HTTPException(status_code=401, detail="能力令牌声明不合法")
        if int(payload.get("acl_epoch", -1)) != int(grant.acl_epoch or 0):
            raise HTTPException(status_code=401, detail="能力令牌声明不合法")
        if str(payload.get("wid") or "") != str(grant.workspace_id or ""):
            raise HTTPException(status_code=401, detail="能力令牌声明不合法")
        if list(payload.get("act") or []) != list(grant.act or []):
            raise HTTPException(status_code=401, detail="能力令牌声明不合法")
        if int(payload.get("utv", -1)) != int(grant.user_token_version or 0):
            raise HTTPException(status_code=401, detail="能力令牌声明不合法")

        user = await self.db.get(User, grant.user_id)
        if user is None or user.is_active is False:
            raise HTTPException(status_code=401, detail="能力令牌账号不可用")
        if int(grant.user_token_version or 0) != int(user.token_version or 0):
            raise HTTPException(status_code=401, detail="能力令牌已因会话变更失效")

        if grant.tenant_id is not None:
            if not await self._tenant_membership_ok(user, int(grant.tenant_id)):
                raise HTTPException(status_code=401, detail="能力令牌租户成员资格已失效")
            if check_acl_epoch:
                epoch = await acl_epoch_for_tenant(self.db, int(grant.tenant_id))
                if int(epoch) != int(grant.acl_epoch or 0):
                    raise HTTPException(status_code=401, detail="能力令牌已因权限变更失效")

        if grant.device_id is not None:
            device = await self.db.get(Device, grant.device_id)
            if (
                device is None
                or int(device.user_id) != int(grant.user_id)
                or device.status != "active"
                or device.revoked_at is not None
            ):
                raise HTTPException(status_code=401, detail="能力令牌绑定设备已撤销")
            if int(device.key_version or 0) != int(grant.device_key_version or 0):
                raise HTTPException(status_code=401, detail="能力令牌绑定设备密钥已轮换")
        if required_device_id is not None and str(grant.device_id or "") != str(required_device_id):
            raise HTTPException(status_code=403, detail="能力令牌绑定设备不匹配")
        if required_session_id is not None and str(grant.session_id or "") != str(required_session_id):
            raise HTTPException(status_code=403, detail="能力令牌会话不匹配")

        if grant.parent_jti:
            await self._load_parent_chain(grant.parent_jti, grant.user_id)

        if grant.audience != audience and grant.audience != "*":
            raise HTTPException(status_code=403, detail="能力令牌受众不匹配")
        if required_agent_id is not None and not act_has_agent(
            grant.act, grant.tenant_id, required_agent_id
        ):
            raise HTTPException(
                status_code=403, detail="能力令牌不是该 agent 的有效委托"
            )
        needed = tuple(required_scopes or ())
        missing = [item for item in needed if not scope_allowed(grant.scopes or [], item)]
        if missing:
            raise HTTPException(
                status_code=403, detail=f"能力令牌缺少权限：{', '.join(missing)}"
            )
        return CapabilityContext(
            user=user,
            jti=grant.jti,
            user_id=grant.user_id,
            tenant_id=grant.tenant_id,
            device_id=str(grant.device_id) if grant.device_id else None,
            workspace_id=str(grant.workspace_id) if grant.workspace_id else None,
            session_id=grant.session_id,
            parent_jti=grant.parent_jti,
            audience=grant.audience,
            scopes=tuple(grant.scopes or ()),
            act=tuple({str(k): str(v) for k, v in item.items()} for item in (grant.act or [])),
            acl_epoch=int(grant.acl_epoch or 0),
            expires_at=expires_at or now,
            grant=grant,
        )

    async def revoke_jti(
        self,
        jti: str,
        *,
        reason: str = "",
        owner_user_id: int | None = None,
    ) -> bool:
        grant = await self.db.get(CapabilityGrant, jti)
        if grant is None:
            raise HTTPException(status_code=404, detail="能力令牌不存在")
        if owner_user_id is not None and int(grant.user_id) != int(owner_user_id):
            raise HTTPException(status_code=404, detail="能力令牌不存在")
        if grant.revoked_at is not None:
            return False
        grant.revoked_at = _now()
        grant.revoke_reason = (reason or "")[:200]
        self._audit(
            user_id=owner_user_id or grant.user_id,
            tenant_id=grant.tenant_id,
            action="revoke",
            target=jti,
            detail={"reason": (reason or "")[:200]},
        )
        await self.db.commit()
        return True

    async def revoke_token(self, token: str, *, reason: str = "") -> bool:
        payload = decode_capability_token(token)
        return await self.revoke_jti(str(payload["jti"]), reason=reason)

    async def revoke_for_device(
        self,
        device_id,
        *,
        reason: str = "device_revoked",
        commit: bool = True,
    ) -> int:
        result = await self.db.execute(
            update(CapabilityGrant)
            .where(
                CapabilityGrant.device_id == device_id,
                CapabilityGrant.revoked_at.is_(None),
            )
            .values(revoked_at=_now(), revoke_reason=reason[:200])
        )
        count = int(result.rowcount or 0)
        if count:
            self._audit(
                user_id=None,
                tenant_id=None,
                action="revoke_for_device",
                target=str(device_id),
                detail={"count": count, "reason": reason[:200]},
            )
        if commit:
            await self.db.commit()
        return count

    async def register_gateway_grant(self, grant) -> CapabilityGrant:
        """把 gateway 预签发的 runtime 能力令牌写入可吊销账本（幂等）。"""
        jti = getattr(grant, "jti", None)
        if not jti:
            raise ValueError("grant missing jti")
        existing = await self.db.get(CapabilityGrant, str(jti))
        if existing is not None:
            return existing
        expires_at = getattr(grant, "expires_at", None)
        if expires_at is None:
            expires_at = _now() + timedelta(seconds=DEFAULT_CAPABILITY_TTL_SECONDS)
        scopes = list(getattr(grant, "scopes", ()) or ())
        audience = getattr(grant, "audience", "") or "build.runtime"
        act = [dict(item) for item in (getattr(grant, "act", ()) or ())]
        device_id = getattr(grant, "device_id", None)
        row = CapabilityGrant(
            jti=str(jti),
            user_id=int(grant.user_id),
            tenant_id=int(grant.tenant_id) if grant.tenant_id is not None else None,
            device_id=None,
            workspace_id=getattr(grant, "workspace_id", None),
            session_id=getattr(grant, "session_id", None),
            parent_jti=getattr(grant, "parent_jti", None),
            audience=str(audience),
            scopes=scopes,
            act=act,
            acl_epoch=int(getattr(grant, "acl_epoch", 0) or 0),
            user_token_version=int(getattr(grant, "user_token_version", 0) or 0),
            device_key_version=None,
            issued_at=_now(),
            expires_at=expires_at,
            created_by=int(grant.user_id),
            meta={"kind": "build_runtime"},
        )
        if device_id is not None:
            from uuid import UUID

            row.device_id = UUID(str(device_id))
            row.device_key_version = getattr(grant, "device_key_version", None)
        self.db.add(row)
        self._audit(
            user_id=int(grant.user_id),
            tenant_id=row.tenant_id,
            action="issue",
            target=row.jti,
            detail={
                "audience": row.audience,
                "scopes": scopes,
                "session_id": row.session_id,
                "parent_jti": row.parent_jti,
                "expires_at": _aware(expires_at).isoformat()
                if _aware(expires_at)
                else None,
                "act": act,
            },
        )
        await self.db.commit()
        await self.db.refresh(row)
        return row

    async def list_grants(
        self, user_id: int, *, include_revoked: bool = False, limit: int = 100
    ) -> list[dict[str, Any]]:
        stmt = select(CapabilityGrant).where(CapabilityGrant.user_id == user_id)
        if not include_revoked:
            stmt = stmt.where(
                CapabilityGrant.revoked_at.is_(None),
                CapabilityGrant.expires_at > _now(),
            )
        rows = (
            await self.db.execute(
                stmt.order_by(CapabilityGrant.issued_at.desc()).limit(min(limit, 200))
            )
        ).scalars().all()
        return [self.serialize_grant(row) for row in rows]

    @staticmethod
    def serialize_grant(row: CapabilityGrant) -> dict[str, Any]:
        return {
            "jti": row.jti,
            "user_id": row.user_id,
            "tenant_id": row.tenant_id,
            "device_id": str(row.device_id) if row.device_id else None,
            "workspace_id": str(row.workspace_id) if row.workspace_id else None,
            "session_id": row.session_id,
            "parent_jti": row.parent_jti,
            "audience": row.audience,
            "scopes": list(row.scopes or []),
            "act": list(row.act or []),
            "acl_epoch": int(row.acl_epoch or 0),
            "issued_at": row.issued_at.isoformat() if row.issued_at else None,
            "expires_at": row.expires_at.isoformat() if row.expires_at else None,
            "revoked_at": row.revoked_at.isoformat() if row.revoked_at else None,
            "revoke_reason": row.revoke_reason,
        }
