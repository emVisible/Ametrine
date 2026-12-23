"""统一设备身份：注册、公钥登记/轮换、吊销（联动移动设备与能力令牌）。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import (
    CapabilityGrant,
    Device,
    MobileDevice,
    MobilePushSubscription,
    MobilePushToken,
    OfflineAuthzPack,
    PluginAudit,
    User,
)

DEVICE_KINDS = ("desktop", "mobile", "runtime", "agent")
TRUST_LEVELS = ("trusted", "standard", "limited")
MAX_PUBLIC_KEY_CHARS = 4096


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat()


def normalize_public_key(raw: str | None) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("public_key 必须是字符串")
    text = raw.strip()
    if not text:
        raise ValueError("public_key 不能为空字符串（不提供请省略或传 null）")
    if len(text) > MAX_PUBLIC_KEY_CHARS:
        raise ValueError(f"public_key 过长（上限 {MAX_PUBLIC_KEY_CHARS} 字符）")
    if "-----BEGIN PUBLIC KEY-----" in text:
        if "-----END PUBLIC KEY-----" not in text:
            raise ValueError("public_key PEM 格式不完整")
        return text
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("public_key 必须是 PEM 公钥或 JWK JSON") from exc
    if not isinstance(parsed, dict) or not parsed.get("kty"):
        raise ValueError("public_key JWK 缺少 kty")
    return text


def serialize_device(row: Device, *, include_public_key: bool = False) -> dict:
    data = {
        "id": str(row.id),
        "user_id": row.user_id,
        "name": row.name,
        "kind": row.kind,
        "key_version": int(row.key_version or 0),
        "has_public_key": bool(row.public_key),
        "trust_level": row.trust_level,
        "status": row.status,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
        "last_seen_at": _iso(row.last_seen_at),
        "revoked_at": _iso(row.revoked_at),
    }
    if include_public_key:
        data["public_key"] = row.public_key
    return data


class DeviceService:
    def __init__(self, db: AsyncSession):
        self.db = db

    def _audit(
        self,
        user: User | None,
        *,
        action: str,
        target: str,
        detail: dict,
        status_text: str = "ok",
    ) -> None:
        self.db.add(
            PluginAudit(
                tenant_id=getattr(user, "tenant_id", None) if user else None,
                user_id=user.id if user else None,
                profile="device",
                action=action,
                target=target[:255],
                status=status_text,
                detail=detail,
            )
        )

    async def _owned(self, user: User, device_id) -> Device:
        try:
            uid = device_id if isinstance(device_id, UUID) else UUID(str(device_id))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=404, detail="设备不存在") from exc
        row = await self.db.get(Device, uid)
        if row is None or int(row.user_id) != int(user.id):
            raise HTTPException(status_code=404, detail="设备不存在")
        return row

    async def list_devices(self, user: User, *, include_revoked: bool = False) -> list[dict]:
        stmt = select(Device).where(Device.user_id == user.id)
        if not include_revoked:
            stmt = stmt.where(Device.status == "active", Device.revoked_at.is_(None))
        rows = (
            await self.db.execute(
                stmt.order_by(Device.created_at.desc(), Device.id.desc())
            )
        ).scalars().all()
        return [serialize_device(row) for row in rows]

    async def register(
        self,
        user: User,
        *,
        name: str = "",
        kind: str = "desktop",
        public_key: str | None = None,
        trust_level: str = "trusted",
        meta: dict | None = None,
    ) -> Device:
        cleaned_name = (name or "").strip()[:120]
        if not cleaned_name:
            raise HTTPException(status_code=422, detail="设备名称不能为空")
        if kind not in DEVICE_KINDS:
            raise HTTPException(
                status_code=422, detail=f"设备类型只能是 {' / '.join(DEVICE_KINDS)}"
            )
        if trust_level not in TRUST_LEVELS:
            raise HTTPException(
                status_code=422, detail=f"信任级别只能是 {' / '.join(TRUST_LEVELS)}"
            )
        try:
            key = normalize_public_key(public_key)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        row = Device(
            user_id=user.id,
            name=cleaned_name,
            kind=kind,
            public_key=key,
            key_version=0,
            status="active",
            trust_level=trust_level,
            meta=dict(meta or {}),
        )
        self.db.add(row)
        await self.db.flush()
        self._audit(
            user,
            action="register",
            target=str(row.id),
            detail={"name": row.name, "kind": row.kind, "has_public_key": bool(key)},
        )
        await self.db.commit()
        await self.db.refresh(row)
        return row

    async def rotate_key(
        self, user: User, device_id: str, public_key: str | None
    ) -> Device:
        row = await self._owned(user, device_id)
        if row.status != "active" or row.revoked_at is not None:
            raise HTTPException(status_code=409, detail="设备已撤销，不能轮换密钥")
        try:
            key = normalize_public_key(public_key)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if key is None:
            raise HTTPException(status_code=422, detail="轮换密钥必须提供新的 public_key")
        if key == row.public_key:
            raise HTTPException(status_code=422, detail="public_key 与当前密钥相同")
        row.public_key = key
        row.key_version = int(row.key_version or 0) + 1
        # 轮换即撤销该设备旧密钥签发的全部能力令牌
        now = _now()
        result = await self.db.execute(
            update(CapabilityGrant)
            .where(
                CapabilityGrant.device_id == row.id,
                CapabilityGrant.revoked_at.is_(None),
            )
            .values(revoked_at=now, revoke_reason="device_key_rotated")
        )
        pack_result = await self.db.execute(
            update(OfflineAuthzPack)
            .where(
                OfflineAuthzPack.device_id == row.id,
                OfflineAuthzPack.revoked_at.is_(None),
            )
            .values(revoked_at=now, revoke_reason="device_key_rotated")
        )
        self._audit(
            user,
            action="rotate_key",
            target=str(row.id),
            detail={
                "key_version": row.key_version,
                "revoked_capabilities": int(result.rowcount or 0),
                "revoked_offline_packs": int(pack_result.rowcount or 0),
            },
        )
        await self.db.commit()
        await self.db.refresh(row)
        return row

    async def revoke(self, user: User, device_id: str) -> dict:
        row = await self._owned(user, device_id)
        if row.status == "revoked" or row.revoked_at is not None:
            raise HTTPException(status_code=409, detail="设备已撤销")
        now = _now()
        row.status = "revoked"
        row.revoked_at = now
        result = await self.db.execute(
            update(CapabilityGrant)
            .where(
                CapabilityGrant.device_id == row.id,
                CapabilityGrant.revoked_at.is_(None),
            )
            .values(revoked_at=now, revoke_reason="device_revoked")
        )
        pack_result = await self.db.execute(
            update(OfflineAuthzPack)
            .where(
                OfflineAuthzPack.device_id == row.id,
                OfflineAuthzPack.revoked_at.is_(None),
            )
            .values(revoked_at=now, revoke_reason="device_revoked")
        )
        mobile_rows = (
            await self.db.execute(
                select(MobileDevice).where(MobileDevice.device_id == row.id)
            )
        ).scalars().all()
        for mobile in mobile_rows:
            mobile.revoked_at = now
            await self.db.execute(
                delete(MobilePushSubscription).where(
                    MobilePushSubscription.device_id == mobile.id
                )
            )
            await self.db.execute(
                delete(MobilePushToken).where(MobilePushToken.device_id == mobile.id)
            )
        self._audit(
            user,
            action="revoke",
            target=str(row.id),
            detail={
                "name": row.name,
                "kind": row.kind,
                "revoked_capabilities": int(result.rowcount or 0),
                "revoked_offline_packs": int(pack_result.rowcount or 0),
                "mobile_devices": len(mobile_rows),
            },
        )
        await self.db.commit()
        return {"ok": True, "id": str(row.id), "revoked_at": now.isoformat()}
