"""移动设备令牌鉴权：只接受 `amtm_` 不透明设备令牌，不接受桌面 JWT。"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.client import get_relation_db
from src.models import Device, MobileDevice, User

MOBILE_TOKEN_PREFIX = "amtm_"
MOBILE_LAST_SEEN_SECONDS = 300

mobile_oauth2_scheme = OAuth2PasswordBearer(
    tokenUrl="/api/mobile/pair", scheme_name="mobile"
)


def hash_mobile_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def unauthorized(detail: str = "移动设备未授权或已撤销") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


@dataclass
class MobileContext:
    user: User
    device: MobileDevice


async def get_mobile_context(
    token: str = Depends(mobile_oauth2_scheme),
    db: AsyncSession = Depends(get_relation_db),
) -> MobileContext:
    """校验设备令牌、设备撤销状态、账号状态与会话版本；节流更新 last_seen_at。"""
    if not token or not token.startswith(MOBILE_TOKEN_PREFIX):
        raise unauthorized()
    digest = hash_mobile_token(token)
    device = (
        await db.execute(
            select(MobileDevice).where(
                MobileDevice.token_hash == digest,
                MobileDevice.revoked_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if device is None:
        raise unauthorized()
    if device.device_id is not None:
        canonical = await db.get(Device, device.device_id)
        if (
            canonical is None
            or int(canonical.user_id) != int(device.user_id)
            or canonical.status != "active"
            or canonical.revoked_at is not None
        ):
            raise unauthorized("设备已撤销")
    user = await db.get(User, device.user_id)
    if user is None or user.is_active is False:
        raise unauthorized("账号已停用或不存在")
    if int(device.token_version or 0) != int(user.token_version or 0):
        raise unauthorized("移动设备已失效，请重新配对")
    from src.rls import activate_rls_tenant  # noqa: PLC0415

    await activate_rls_tenant(db, getattr(user, "tenant_id", None))

    now = datetime.now(timezone.utc)
    last = device.last_seen_at
    if last is not None and last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    if last is None or (now - last).total_seconds() >= MOBILE_LAST_SEEN_SECONDS:
        device.last_seen_at = now
        await db.commit()
    return MobileContext(user=user, device=device)
