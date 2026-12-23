"""签名离线授权包（Offline Authz Pack）：TTL / acl_epoch / scope / 设备绑定 / 可吊销。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable
from uuid import UUID, uuid4

from fastapi import HTTPException
from jose import JWTError, jwt
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.capability.service import normalize_scopes, scope_allowed
from src.config import algorithm, secret_key
from src.models import (
    Device,
    OfflineAuthzPack,
    PluginAudit,
    Tenant,
    TenantMember,
    User,
)
from src.tenant_scope import acl_epoch_for_tenant

OFFLINE_PACK_PREFIX = "offp_"
OFFLINE_PACK_TYP = "offline_authz"
ALLOWED_OFFLINE_SCOPES = ("offline:read", "offline:write")
DEFAULT_OFFLINE_TTL_SECONDS = 24 * 60 * 60
MAX_OFFLINE_TTL_SECONDS = 7 * 24 * 60 * 60


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def encode_pack_token(claims: dict[str, Any]) -> str:
    encoded = jwt.encode(claims, secret_key, algorithm=algorithm)
    return f"{OFFLINE_PACK_PREFIX}{encoded}"


def decode_pack_token(token: str) -> dict[str, Any]:
    if not token or not token.startswith(OFFLINE_PACK_PREFIX):
        raise HTTPException(status_code=401, detail="离线授权包格式无效")
    raw = token[len(OFFLINE_PACK_PREFIX) :]
    try:
        payload = jwt.decode(raw, key=secret_key, algorithms=[algorithm])
    except JWTError as exc:
        raise HTTPException(status_code=401, detail="离线授权包无效或已过期") from exc
    if payload.get("typ") != OFFLINE_PACK_TYP or not payload.get("jti"):
        raise HTTPException(status_code=401, detail="离线授权包声明不合法")
    return payload


async def _membership_ok(db: AsyncSession, user: User, tenant_id: int) -> bool:
    member = (
        await db.execute(
            select(TenantMember.id).where(
                TenantMember.user_id == user.id,
                TenantMember.tenant_id == int(tenant_id),
            )
        )
    ).scalar_one_or_none()
    return member is not None


async def personal_tenant_for(db: AsyncSession, user: User) -> tuple[int, Tenant]:
    """离线能力首批仅支持个人租户；解析当前用户的个人租户并校验成员资格。"""
    tid = getattr(user, "personal_tenant_id", None)
    if not tid:
        tid = await db.scalar(
            select(TenantMember.tenant_id)
            .join(Tenant, Tenant.id == TenantMember.tenant_id)
            .where(
                TenantMember.user_id == user.id,
                Tenant.mode == "personal",
            )
            .limit(1)
        )
    if not tid:
        active = getattr(user, "tenant_id", None)
        if active is not None:
            active_tenant = await db.get(Tenant, int(active))
            if active_tenant is not None and active_tenant.mode != "personal":
                raise HTTPException(
                    status_code=403,
                    detail="离线能力首批仅支持个人租户（团队共享空间需在线）",
                )
        raise HTTPException(status_code=400, detail="当前账号没有绑定个人租户，离线能力不可用")
    tenant = await db.get(Tenant, int(tid))
    if tenant is None:
        raise HTTPException(status_code=404, detail="租户不存在")
    if tenant.mode != "personal":
        raise HTTPException(
            status_code=403, detail="离线能力首批仅支持个人租户（团队共享空间需在线）"
        )
    if not await _membership_ok(db, user, int(tid)):
        raise HTTPException(status_code=403, detail="不是该租户的有效成员")
    return int(tenant.id), tenant


@dataclass
class OfflinePackContext:
    user: User
    row: OfflineAuthzPack
    tenant_id: int
    scopes: tuple[str, ...]
    acl_epoch: int
    expires_at: datetime
    device_id: str | None

    def has_scope(self, needed: str) -> bool:
        return scope_allowed(self.scopes, needed)


class OfflineAuthzService:
    def __init__(self, db: AsyncSession):
        self.db = db

    def _audit(
        self,
        user: User | None,
        *,
        tenant_id: int | None,
        action: str,
        target: str,
        detail: dict[str, Any],
        status_text: str = "ok",
    ) -> None:
        self.db.add(
            PluginAudit(
                tenant_id=tenant_id,
                user_id=user.id if user else None,
                profile="offline",
                action=action,
                target=target[:255],
                status=status_text,
                detail=detail,
            )
        )

    @staticmethod
    def _status(
        row: OfflineAuthzPack,
        current_epoch: int | None = None,
        current_utv: int | None = None,
    ) -> str:
        now = _now()
        if row.revoked_at is not None:
            return "revoked"
        expires = _aware(row.expires_at)
        if expires is not None and expires <= now:
            return "expired"
        if current_epoch is not None and int(current_epoch) != int(row.acl_epoch or 0):
            return "stale"
        if current_utv is not None and int(current_utv) != int(
            row.user_token_version or 0
        ):
            return "stale"
        return "active"

    @classmethod
    def serialize_pack(
        cls,
        row: OfflineAuthzPack,
        *,
        current_epoch: int | None = None,
        current_utv: int | None = None,
    ) -> dict[str, Any]:
        return {
            "jti": row.jti,
            "user_id": row.user_id,
            "tenant_id": row.tenant_id,
            "device_id": str(row.device_id) if row.device_id else None,
            "scopes": list(row.scopes or []),
            "acl_epoch": int(row.acl_epoch or 0),
            "issued_at": _iso(row.issued_at),
            "expires_at": _iso(row.expires_at),
            "revoked_at": _iso(row.revoked_at),
            "revoke_reason": row.revoke_reason,
            "status": cls._status(row, current_epoch, current_utv),
            "meta": dict(row.meta or {}),
        }

    async def issue(
        self,
        user: User,
        *,
        ttl_seconds: int = DEFAULT_OFFLINE_TTL_SECONDS,
        scopes: Iterable[str] | None = None,
        device_id: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if user is None or user.is_active is False:
            raise HTTPException(status_code=403, detail="账号不可用")
        if ttl_seconds < 1 or ttl_seconds > MAX_OFFLINE_TTL_SECONDS:
            raise HTTPException(
                status_code=422,
                detail=f"ttl_seconds 必须在 1..{MAX_OFFLINE_TTL_SECONDS} 之间",
            )
        tenant_id, _tenant = await personal_tenant_for(self.db, user)
        requested = tuple(scopes) if scopes is not None else ALLOWED_OFFLINE_SCOPES
        scope_tuple = normalize_scopes(requested)
        unknown = [item for item in scope_tuple if item not in ALLOWED_OFFLINE_SCOPES]
        if unknown:
            raise HTTPException(
                status_code=422,
                detail=f"离线授权 scope 只允许：{', '.join(ALLOWED_OFFLINE_SCOPES)}",
            )
        device: Device | None = None
        if device_id is not None:
            try:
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
        epoch = await acl_epoch_for_tenant(self.db, tenant_id)
        now = _now()
        expires_at = now + timedelta(seconds=int(ttl_seconds))
        jti = str(uuid4())
        claims = {
            "typ": OFFLINE_PACK_TYP,
            "jti": jti,
            "sub": str(user.id),
            "tid": int(tenant_id),
            "dev": str(device.id) if device is not None else None,
            "scope": list(scope_tuple),
            "acl_epoch": int(epoch),
            "utv": int(user.token_version or 0),
            "iat": int(now.timestamp()),
            "exp": int(expires_at.timestamp()),
        }
        token = encode_pack_token(claims)
        row = OfflineAuthzPack(
            jti=jti,
            user_id=user.id,
            tenant_id=tenant_id,
            device_id=device.id if device is not None else None,
            scopes=list(scope_tuple),
            acl_epoch=int(epoch),
            user_token_version=int(user.token_version or 0),
            device_key_version=int(device.key_version or 0) if device is not None else None,
            issued_at=now,
            expires_at=expires_at,
            created_by=user.id,
            meta=dict(meta or {}),
        )
        self.db.add(row)
        self._audit(
            user,
            tenant_id=tenant_id,
            action="pack_issue",
            target=jti,
            detail={
                "scopes": list(scope_tuple),
                "acl_epoch": int(epoch),
                "ttl_seconds": int(ttl_seconds),
                "device_id": claims["dev"],
                "expires_at": expires_at.isoformat(),
            },
        )
        await self.db.commit()
        await self.db.refresh(row)
        return {
            "pack": token,
            "jti": jti,
            "tenant_id": tenant_id,
            "device_id": claims["dev"],
            "scopes": list(scope_tuple),
            "acl_epoch": int(epoch),
            "issued_at": now.isoformat(),
            "expires_at": expires_at.isoformat(),
            "ttl_seconds": int(ttl_seconds),
        }

    async def verify(
        self,
        token: str,
        *,
        user: User,
        required_scopes: Iterable[str] = (),
        tenant_id: int | None = None,
        check_acl_epoch: bool = True,
        check_device: bool = True,
    ) -> OfflinePackContext:
        payload = decode_pack_token(token)
        jti = str(payload.get("jti"))
        row = await self.db.get(OfflineAuthzPack, jti)
        if row is None:
            raise HTTPException(status_code=401, detail="离线授权包不存在")
        now = _now()
        if row.revoked_at is not None:
            raise HTTPException(status_code=401, detail="离线授权包已撤销")
        expires_at = _aware(row.expires_at)
        if expires_at is not None and expires_at <= now:
            raise HTTPException(status_code=401, detail="离线授权包已过期，请重新签发")
        if str(payload.get("sub")) != str(row.user_id) or int(row.user_id) != int(user.id):
            raise HTTPException(status_code=401, detail="离线授权包不属于当前账号")
        if payload.get("tid") != row.tenant_id or (
            tenant_id is not None and int(row.tenant_id) != int(tenant_id)
        ):
            raise HTTPException(status_code=403, detail="离线授权包租户与当前上下文不一致")
        if str(payload.get("dev") or "") != str(row.device_id or ""):
            raise HTTPException(status_code=401, detail="离线授权包声明不合法")
        claims_scope = list(payload.get("scope") or [])
        if claims_scope != list(row.scopes or []):
            raise HTTPException(status_code=401, detail="离线授权包声明不合法")
        if int(payload.get("acl_epoch", -1)) != int(row.acl_epoch or 0):
            raise HTTPException(status_code=401, detail="离线授权包声明不合法")
        if int(payload.get("utv", -1)) != int(row.user_token_version or 0):
            raise HTTPException(status_code=401, detail="离线授权包声明不合法")
        if user.is_active is False:
            raise HTTPException(status_code=401, detail="离线授权包账号不可用")
        if int(row.user_token_version or 0) != int(user.token_version or 0):
            raise HTTPException(status_code=401, detail="离线授权包已因会话变更失效")
        if not await _membership_ok(self.db, user, int(row.tenant_id)):
            raise HTTPException(status_code=401, detail="离线授权包租户成员资格已失效")
        if check_acl_epoch:
            epoch = await acl_epoch_for_tenant(self.db, int(row.tenant_id))
            if int(epoch) != int(row.acl_epoch or 0):
                raise HTTPException(
                    status_code=401,
                    detail="离线授权包已因权限变更失效，请联网重新签发",
                )
        if row.device_id is not None:
            device = await self.db.get(Device, row.device_id)
            if (
                device is None
                or int(device.user_id) != int(row.user_id)
                or device.status != "active"
                or device.revoked_at is not None
            ):
                raise HTTPException(status_code=401, detail="离线授权包绑定设备已撤销")
            if check_device and int(device.key_version or 0) != int(
                row.device_key_version or 0
            ):
                raise HTTPException(status_code=401, detail="离线授权包绑定设备密钥已轮换")
        needed = tuple(required_scopes or ())
        missing = [item for item in needed if not scope_allowed(row.scopes or [], item)]
        if missing:
            raise HTTPException(
                status_code=403, detail=f"离线授权包缺少权限：{', '.join(missing)}"
            )
        return OfflinePackContext(
            user=user,
            row=row,
            tenant_id=int(row.tenant_id),
            scopes=tuple(row.scopes or ()),
            acl_epoch=int(row.acl_epoch or 0),
            expires_at=expires_at or now,
            device_id=str(row.device_id) if row.device_id else None,
        )

    async def list_packs(self, user: User) -> list[dict[str, Any]]:
        tenant_id, _tenant = await personal_tenant_for(self.db, user)
        epoch = await acl_epoch_for_tenant(self.db, tenant_id)
        rows = (
            await self.db.execute(
                select(OfflineAuthzPack)
                .where(OfflineAuthzPack.user_id == user.id)
                .order_by(OfflineAuthzPack.issued_at.desc(), OfflineAuthzPack.jti.desc())
                .limit(100)
            )
        ).scalars().all()
        return [
            self.serialize_pack(
                row,
                current_epoch=epoch,
                current_utv=int(user.token_version or 0),
            )
            for row in rows
            if int(row.tenant_id) == int(tenant_id)
        ]

    async def revoke(
        self, user: User, jti: str, *, reason: str = "user_revoked"
    ) -> bool:
        row = await self.db.get(OfflineAuthzPack, jti)
        if row is None or int(row.user_id) != int(user.id):
            raise HTTPException(status_code=404, detail="离线授权包不存在")
        if row.revoked_at is not None:
            return False
        row.revoked_at = _now()
        row.revoke_reason = reason[:200]
        self._audit(
            user,
            tenant_id=row.tenant_id,
            action="pack_revoke",
            target=row.jti,
            detail={"reason": reason[:200]},
        )
        await self.db.commit()
        return True

    async def revoke_for_device(
        self, device_id, *, reason: str = "device_revoked", commit: bool = True
    ) -> int:
        result = await self.db.execute(
            update(OfflineAuthzPack)
            .where(
                OfflineAuthzPack.device_id == device_id,
                OfflineAuthzPack.revoked_at.is_(None),
            )
            .values(revoked_at=_now(), revoke_reason=reason[:200])
        )
        if commit:
            await self.db.commit()
        return int(result.rowcount or 0)
