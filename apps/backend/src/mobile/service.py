"""移动设备配对、设备管理与推送订阅服务。"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import quote, urlparse
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

import segno

from src.config import settings
from src.middleware.logger import config_logger
from src.models import (
    CapabilityGrant,
    Device,
    MobileDevice,
    MobilePushSubscription,
    MobilePushToken,
    OfflineAuthzPack,
    PluginAudit,
    TenantMember,
    User,
)

from .auth import MOBILE_TOKEN_PREFIX, hash_mobile_token

PAIR_TTL_SECONDS = 600
PAIR_MAX_FAILURES = 10
PAIR_FAIL_WINDOW_SECONDS = 900
PAIR_CODE_LENGTH = 10
PAIR_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
PAIR_INVALID_DETAIL = "配对码无效或已过期"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def normalize_pairing_code(raw: Any) -> str:
    text = str(raw or "").strip().upper().replace("-", "").replace(" ", "")
    if len(text) != PAIR_CODE_LENGTH or any(ch not in PAIR_ALPHABET for ch in text):
        raise ValueError("invalid pairing code format")
    return text


def format_pairing_code(code: str) -> str:
    return f"{code[:5]}-{code[5:]}"


def _pair_code_key(normalized: str) -> str:
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    return f"mobile:pair:code:{digest}"


def _pair_fail_key(ip: str) -> str:
    return f"mobile:pair:fail:{(ip or 'unknown')[:64]}"


def _is_dev_http_host(hostname: str) -> bool:
    host = (hostname or "").lower().strip("[]")
    if host in ("localhost", "127.0.0.1", "::1"):
        return True
    if host.startswith("10.") or host.startswith("192.168."):
        return True
    parts = host.split(".")
    return (
        len(parts) == 4
        and parts[0] == "172"
        and parts[1].isdigit()
        and 16 <= int(parts[1]) <= 31
    )


def _valid_public_base(raw: str) -> Optional[str]:
    base = str(raw or "").strip().rstrip("/")
    if not base:
        return None
    try:
        parsed = urlparse(base)
    except ValueError:
        return None
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return None
    if parsed.scheme == "https":
        if not parsed.hostname:
            return None
    elif parsed.scheme == "http":
        if not _is_dev_http_host(parsed.hostname or ""):
            return None
    else:
        return None
    return base


def pairing_url(code: str, base_url: Optional[str] = None) -> Optional[str]:
    raw = (
        base_url
        if base_url is not None
        else getattr(settings, "mobile_public_url", "")
    )
    base = _valid_public_base(raw)
    if base is None:
        return None
    return f"{base}/m/pair?code={quote(format_pairing_code(code), safe='-')}"


def default_pairing_base_url() -> str:
    """桌面设置页预填地址：配置了 MOBILE_PUBLIC_URL 用它，否则给 USB adb reverse 可用的本机地址。"""
    return (
        _valid_public_base(getattr(settings, "mobile_public_url", ""))
        or "http://localhost:3000"
    )


def pair_url_configured() -> bool:
    return _valid_public_base(getattr(settings, "mobile_public_url", "")) is not None


def qr_svg_for(text: str) -> Optional[str]:
    """把配对链接渲染为内联 SVG（仅供本机桌面设置页展示；失败返回 None）。"""
    if not text:
        return None
    try:
        # omitsize=True 保留 viewBox、去掉固定 width/height：桌面容器用 CSS 缩放时
        # 才不会因为缺 viewBox 而被裁剪（QR 右上/右下静区被切会直接扫不出来）。
        svg = segno.make(text, error="m").svg_inline(
            scale=4, border=2, dark="#111111", light="#ffffff", omitsize=True
        )
        return str(svg)
    except Exception as exc:  # noqa: BLE001
        config_logger.warning("pairing qr render failed: %s", type(exc).__name__)
        return None


def clean_device_name(raw: Any) -> str:
    text = " ".join(str(raw or "").split())[:80].strip()
    return text or "移动设备"


def serialize_device(
    row: MobileDevice, push_subscriptions: int = 0, push_tokens: int = 0
) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "name": row.name,
        "created_at": _iso(row.created_at),
        "last_seen_at": _iso(row.last_seen_at),
        "push_subscriptions": int(push_subscriptions or 0),
        "push_tokens": int(push_tokens or 0),
    }


def serialize_subscription(row: MobilePushSubscription) -> dict[str, Any]:
    """只暴露订阅元数据，不回显 endpoint / p256dh / auth。"""
    return {
        "id": str(row.id),
        "locale": row.locale,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def serialize_native_token(row: MobilePushToken) -> dict[str, Any]:
    """只暴露原生推送 token 元数据，不回显 token 原文。"""
    return {
        "id": str(row.id),
        "provider": row.provider,
        "platform": row.platform,
        "locale": row.locale,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


class MobileDeviceService:
    def __init__(self, db: AsyncSession, redis_client: Any = None):
        self.db = db
        self.redis = redis_client

    def _audit(
        self,
        user: Optional[User],
        *,
        action: str,
        target: str,
        detail: dict[str, Any],
        status: str = "ok",
    ) -> None:
        self.db.add(
            PluginAudit(
                tenant_id=getattr(user, "tenant_id", None) if user else None,
                user_id=user.id if user else None,
                profile="mobile",
                action=action,
                target=target[:255],
                status=status,
                detail=detail,
            )
        )

    async def _audit_pair_failed(self, reason: str) -> None:
        try:
            self._audit(
                None,
                action="pair_failed",
                target="pair",
                detail={"reason": reason},
                status="failed",
            )
            await self.db.commit()
        except Exception as exc:  # noqa: BLE001 失败审计不掩盖主错误
            try:
                await self.db.rollback()
            except Exception:  # noqa: BLE001
                pass
            config_logger.warning("mobile pair_failed audit failed: %s", type(exc).__name__)

    def _check_rate(self, ip: str) -> None:
        key = _pair_fail_key(ip)
        try:
            failures = int(self.redis.get(key) or 0)
        except Exception as exc:  # noqa: BLE001
            config_logger.warning("mobile pair rate read failed: %s", type(exc).__name__)
            failures = 0
        if failures >= PAIR_MAX_FAILURES:
            raise HTTPException(status_code=429, detail="配对尝试次数过多，请稍后再试")

    def _record_failure(self, ip: str) -> None:
        key = _pair_fail_key(ip)
        try:
            count = self.redis.incr(key)
            if count == 1:
                self.redis.expire(key, PAIR_FAIL_WINDOW_SECONDS)
        except Exception as exc:  # noqa: BLE001
            config_logger.warning("mobile pair rate write failed: %s", type(exc).__name__)

    async def create_pairing_code(
        self, user: User, base_url: Optional[str] = None
    ) -> dict[str, Any]:
        resolved_base: Optional[str] = None
        if base_url is not None:
            resolved_base = _valid_public_base(base_url)
            if resolved_base is None:
                raise HTTPException(
                    status_code=422,
                    detail="配对地址必须是 HTTPS（本机开发可用 http://localhost 或私有网段地址）",
                )
        code = "".join(secrets.choice(PAIR_ALPHABET) for _ in range(PAIR_CODE_LENGTH))
        value = json.dumps(
            {"user_id": user.id, "tv": int(user.token_version or 0)},
            separators=(",", ":"),
        )
        try:
            self.redis.set(_pair_code_key(code), value, ex=PAIR_TTL_SECONDS)
        except Exception as exc:  # noqa: BLE001
            config_logger.warning("mobile pairing code store failed: %s", type(exc).__name__)
            raise HTTPException(
                status_code=503, detail="移动配对服务暂不可用（Redis），请稍后重试"
            ) from exc
        self._audit(
            user,
            action="pairing_code",
            target=str(user.id),
            detail={"expires_in": PAIR_TTL_SECONDS},
        )
        await self.db.commit()
        expires_at = (_now() + timedelta(seconds=PAIR_TTL_SECONDS)).isoformat()
        url = pairing_url(code, resolved_base)
        return {
            "code": format_pairing_code(code),
            "expires_in": PAIR_TTL_SECONDS,
            "expires_at": expires_at,
            "pair_url": url,
            "qr_svg": qr_svg_for(url) if url else None,
        }

    async def pair_device(
        self, code: str, device_name: Optional[str], ip: str
    ) -> dict[str, Any]:
        self._check_rate(ip)
        try:
            normalized = normalize_pairing_code(code)
        except ValueError:
            self._record_failure(ip)
            await self._audit_pair_failed("invalid_format")
            raise HTTPException(status_code=400, detail=PAIR_INVALID_DETAIL) from None
        key = _pair_code_key(normalized)
        try:
            raw = self.redis.getdel(key)
        except Exception as exc:  # noqa: BLE001
            config_logger.warning("mobile pairing code read failed: %s", type(exc).__name__)
            raise HTTPException(
                status_code=503, detail="移动配对服务暂不可用（Redis），请稍后重试"
            ) from exc
        if raw is None:
            self._record_failure(ip)
            await self._audit_pair_failed("invalid_or_expired")
            raise HTTPException(status_code=400, detail=PAIR_INVALID_DETAIL)
        try:
            payload = json.loads(raw)
            user_id = int(payload["user_id"])
            token_version = int(payload["tv"])
        except Exception:  # noqa: BLE001
            self._record_failure(ip)
            await self._audit_pair_failed("invalid_or_expired")
            raise HTTPException(status_code=400, detail=PAIR_INVALID_DETAIL) from None
        user = await self.db.get(User, user_id)
        if (
            user is None
            or user.is_active is False
            or int(user.token_version or 0) != token_version
        ):
            self._record_failure(ip)
            await self._audit_pair_failed("account_invalid")
            raise HTTPException(status_code=400, detail=PAIR_INVALID_DETAIL)

        token = f"{MOBILE_TOKEN_PREFIX}{secrets.token_urlsafe(48)}"
        device_name = clean_device_name(device_name)
        canonical = Device(
            user_id=user.id,
            name=device_name,
            kind="mobile",
            trust_level="trusted",
            meta={"via": "mobile_pair"},
        )
        self.db.add(canonical)
        await self.db.flush()
        device = MobileDevice(
            user_id=user.id,
            device_id=canonical.id,
            name=device_name,
            token_hash=hash_mobile_token(token),
            token_version=int(user.token_version or 0),
        )
        self.db.add(device)
        await self.db.flush()
        self._audit(
            user,
            action="pair",
            target=str(device.id),
            detail={"name": device.name},
        )
        try:
            self.redis.delete(_pair_fail_key(ip))
        except Exception:  # noqa: BLE001
            pass
        await self.db.commit()
        await self.db.refresh(device)
        return {"token": token, "device": serialize_device(device)}

    async def list_devices(self, user: User) -> list[dict[str, Any]]:
        rows = list(
            (
                await self.db.execute(
                    select(MobileDevice)
                    .where(
                        MobileDevice.user_id == user.id,
                        MobileDevice.revoked_at.is_(None),
                    )
                    .order_by(MobileDevice.created_at.desc(), MobileDevice.id.desc())
                )
            )
            .scalars()
            .all()
        )
        counts: dict[UUID, int] = {}
        token_counts: dict[UUID, int] = {}
        if rows:
            ids = [row.id for row in rows]
            counts = {
                device_id: int(count or 0)
                for device_id, count in (
                    await self.db.execute(
                        select(
                            MobilePushSubscription.device_id,
                            func.count(),
                        )
                        .where(
                            MobilePushSubscription.device_id.in_(ids),
                            MobilePushSubscription.disabled_at.is_(None),
                        )
                        .group_by(MobilePushSubscription.device_id)
                    )
                ).all()
            }
            token_counts = {
                device_id: int(count or 0)
                for device_id, count in (
                    await self.db.execute(
                        select(
                            MobilePushToken.device_id,
                            func.count(),
                        )
                        .where(
                            MobilePushToken.device_id.in_(ids),
                            MobilePushToken.disabled_at.is_(None),
                        )
                        .group_by(MobilePushToken.device_id)
                    )
                ).all()
            }
        return [
            serialize_device(
                row, counts.get(row.id, 0), token_counts.get(row.id, 0)
            )
            for row in rows
        ]

    async def _revoke_row(self, row: MobileDevice, actor: User) -> dict[str, Any]:
        now = _now()
        row.revoked_at = now
        if row.device_id is not None:
            canonical = await self.db.get(Device, row.device_id)
            if canonical is not None:
                canonical.status = "revoked"
                canonical.revoked_at = canonical.revoked_at or now
            await self.db.execute(
                update(CapabilityGrant)
                .where(
                    CapabilityGrant.device_id == row.device_id,
                    CapabilityGrant.revoked_at.is_(None),
                )
                .values(revoked_at=now, revoke_reason="mobile_device_revoked")
            )
            await self.db.execute(
                update(OfflineAuthzPack)
                .where(
                    OfflineAuthzPack.device_id == row.device_id,
                    OfflineAuthzPack.revoked_at.is_(None),
                )
                .values(revoked_at=now, revoke_reason="mobile_device_revoked")
            )
        await self.db.execute(
            delete(MobilePushSubscription).where(
                MobilePushSubscription.device_id == row.id
            )
        )
        await self.db.execute(
            delete(MobilePushToken).where(MobilePushToken.device_id == row.id)
        )
        self._audit(
            actor,
            action="revoke",
            target=str(row.id),
            detail={"name": row.name},
        )
        await self.db.commit()
        return {"ok": True, "id": str(row.id)}

    async def revoke_device(self, user: User, device_id: str) -> dict[str, Any]:
        try:
            uid = UUID(str(device_id))
        except (ValueError, TypeError, AttributeError):
            raise HTTPException(status_code=404, detail="移动设备不存在") from None
        row = (
            await self.db.execute(
                select(MobileDevice).where(
                    MobileDevice.id == uid,
                    MobileDevice.user_id == user.id,
                    MobileDevice.revoked_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="移动设备不存在")
        return await self._revoke_row(row, user)


class MobilePushService:
    def __init__(self, db: AsyncSession):
        self.db = db

    def _audit(
        self,
        user: User,
        *,
        action: str,
        target: str,
        detail: dict[str, Any],
    ) -> None:
        self.db.add(
            PluginAudit(
                tenant_id=getattr(user, "tenant_id", None),
                user_id=user.id,
                profile="mobile",
                action=action,
                target=target[:255],
                status="ok",
                detail=detail,
            )
        )

    async def subscribe(
        self, user: User, device: MobileDevice, body: Any
    ) -> dict[str, Any]:
        endpoint = str(getattr(body, "endpoint", "") or "").strip()
        try:
            parsed = urlparse(endpoint)
        except ValueError:
            parsed = None
        if (
            not endpoint
            or len(endpoint) > 1024
            or parsed is None
            or parsed.scheme != "https"
            or not parsed.hostname
        ):
            raise HTTPException(status_code=422, detail="推送订阅端点必须是 https URL")
        p256dh = str(getattr(body, "p256dh", "") or "").strip()
        auth = str(getattr(body, "auth", "") or "").strip()
        if not p256dh or not auth or len(p256dh) > 255 or len(auth) > 255:
            raise HTTPException(status_code=422, detail="推送订阅密钥不完整")
        locale_raw = str(getattr(body, "locale", "") or "").strip().lower()
        locale = "en" if locale_raw.startswith("en") else "zh-CN"
        row = (
            await self.db.execute(
                select(MobilePushSubscription).where(
                    MobilePushSubscription.device_id == device.id,
                    MobilePushSubscription.endpoint == endpoint,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            row = MobilePushSubscription(
                device_id=device.id,
                endpoint=endpoint,
                p256dh=p256dh,
                auth=auth,
                locale=locale,
            )
            self.db.add(row)
        else:
            row.p256dh = p256dh
            row.auth = auth
            row.locale = locale
            row.disabled_at = None
            row.last_error = ""
        await self.db.flush()
        self._audit(
            user,
            action="push_subscribe",
            target=str(device.id),
            detail={"subscription_id": str(row.id), "locale": locale},
        )
        await self.db.commit()
        await self.db.refresh(row)
        return serialize_subscription(row)

    async def unsubscribe(
        self, user: User, device: MobileDevice, endpoint: str
    ) -> dict[str, Any]:
        target = str(endpoint or "").strip()
        row = (
            await self.db.execute(
                select(MobilePushSubscription).where(
                    MobilePushSubscription.device_id == device.id,
                    MobilePushSubscription.endpoint == target,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="推送订阅不存在")
        sid = str(row.id)
        await self.db.delete(row)
        self._audit(
            user,
            action="push_unsubscribe",
            target=str(device.id),
            detail={"subscription_id": sid},
        )
        await self.db.commit()
        return {"ok": True, "id": sid}

    async def subscribe_native(
        self, user: User, device: MobileDevice, body: Any
    ) -> dict[str, Any]:
        provider = str(getattr(body, "provider", "expo") or "expo").strip().lower()
        token = str(getattr(body, "token", "") or "").strip()
        platform = str(getattr(body, "platform", "") or "").strip().lower()
        if provider != "expo" or platform not in ("ios", "android") or not token:
            raise HTTPException(status_code=422, detail="原生推送 token 参数不合法")
        locale_raw = str(getattr(body, "locale", "") or "").strip().lower()
        locale = "en" if locale_raw.startswith("en") else "zh-CN"
        row = (
            await self.db.execute(
                select(MobilePushToken).where(
                    MobilePushToken.provider == provider,
                    MobilePushToken.token == token,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            row = MobilePushToken(
                device_id=device.id,
                provider=provider,
                token=token,
                platform=platform,
                locale=locale,
            )
            self.db.add(row)
        else:
            row.device_id = device.id
            row.platform = platform
            row.locale = locale
            row.disabled_at = None
            row.last_error = ""
        await self.db.flush()
        self._audit(
            user,
            action="push_token_register",
            target=str(device.id),
            detail={
                "token_id": str(row.id),
                "provider": provider,
                "platform": platform,
                "locale": locale,
            },
        )
        await self.db.commit()
        await self.db.refresh(row)
        return serialize_native_token(row)

    async def unsubscribe_native(
        self, user: User, device: MobileDevice, token: str
    ) -> dict[str, Any]:
        target = str(token or "").strip()
        row = (
            await self.db.execute(
                select(MobilePushToken).where(
                    MobilePushToken.device_id == device.id,
                    MobilePushToken.provider == "expo",
                    MobilePushToken.token == target,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="原生推送 token 不存在")
        tid = str(row.id)
        await self.db.delete(row)
        self._audit(
            user,
            action="push_token_unregister",
            target=str(device.id),
            detail={"token_id": tid, "provider": "expo"},
        )
        await self.db.commit()
        return {"ok": True, "id": tid}
