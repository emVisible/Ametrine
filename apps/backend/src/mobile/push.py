"""移动端推送：Web Push（PWA）与 Expo 原生（Amy）统一最小载荷投递。

边界：
* 载荷只含通用标题 + 路由 id/URL/tag，不含任务标题/正文/摘要/个人内容。
* 通知走既有 `PaNotification` outbox；撤回/回答后不再新增或继续投递。
* 未配置/配置无效时明确禁用，不伪造订阅或送达；日志不打印 endpoint/token/密钥。
"""

from __future__ import annotations

import asyncio
import base64
import functools
import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

import anyio
import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import settings
from src.middleware.logger import config_logger
from src.models import (
    MobileDevice,
    MobilePushDelivery,
    MobilePushSubscription,
    MobilePushToken,
    PaNotification,
)

DEFAULT_EXPO_PUSH_URL = "https://exp.host/--/api/v2/push/send"
AMY_ANDROID_CHANNEL = "amy-attention"

PUSH_TTL_SECONDS = 3600
PUSH_TIMEOUT_SECONDS = 10
PUSH_MAX_ATTEMPTS = 3
PUSH_NOTIFICATION_MAX_AGE_HOURS = 24
PUSH_RETRY_BASE_SECONDS = 30
PUSH_BATCH_DELIVERIES = 200
PUSH_BATCH_NOTIFICATIONS = 50

PUSH_TITLE_ZH = "Ametrine 有待你处理的事项"
PUSH_TITLE_EN = "Something needs you in Ametrine"


@dataclass
class PushSendResult:
    kind: str  # sent | gone | permanent | retry
    status_code: int | None = None
    detail: str = ""


def _env_or_setting(env_name: str, attr: str) -> str:
    raw = os.environ.get(env_name)
    if raw is not None:
        return raw.strip()
    return str(getattr(settings, attr, "") or "").strip()


def _b64url_decode(value: str) -> bytes:
    padded = value + "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def _vapid_check() -> tuple[Optional[dict[str, str]], str]:
    public = _env_or_setting("VAPID_PUBLIC_KEY", "vapid_public_key")
    private = _env_or_setting("VAPID_PRIVATE_KEY", "vapid_private_key")
    subject = _env_or_setting("VAPID_SUBJECT", "vapid_subject")
    if not public or not private or not subject:
        return None, "not_configured"
    if not (subject.startswith("mailto:") or subject.startswith("https://")):
        return None, "invalid_config"
    try:
        pub_bytes = _b64url_decode(public)
        priv_bytes = _b64url_decode(private)
    except Exception:  # noqa: BLE001
        return None, "invalid_config"
    if len(pub_bytes) != 65 or pub_bytes[0] != 0x04 or len(priv_bytes) != 32:
        return None, "invalid_config"
    return {"public_key": public, "private_key": private, "subject": subject}, "ok"


def vapid_config() -> Optional[dict[str, str]]:
    cfg, _reason = _vapid_check()
    return cfg


def push_enabled() -> bool:
    return vapid_config() is not None


def public_push_config() -> dict[str, Any]:
    cfg, reason = _vapid_check()
    native = {"provider": "expo", "enabled": True}
    if cfg is None:
        return {
            "push_enabled": False,
            "vapid_public_key": None,
            "reason": reason,
            "native_push": native,
        }
    return {
        "push_enabled": True,
        "vapid_public_key": cfg["public_key"],
        "reason": "ok",
        "native_push": native,
    }


def expo_push_config() -> dict[str, str]:
    return {
        "url": _env_or_setting("EXPO_PUSH_URL", "expo_push_url")
        or DEFAULT_EXPO_PUSH_URL,
        "access_token": _env_or_setting("EXPO_ACCESS_TOKEN", "expo_access_token"),
    }


def push_title(locale: str) -> str:
    return PUSH_TITLE_EN if str(locale or "").lower().startswith("en") else PUSH_TITLE_ZH


def build_push_payload(row: PaNotification, locale: str = "zh-CN") -> dict[str, Any]:
    """最小载荷：只有通用标题、路由 id/URL/tag；绝不含任务标题、正文或用户内容。"""
    attention_id = str(row.attention_id) if row.attention_id else None
    task_id = str(row.task_id) if row.task_id else None
    if attention_id:
        url = f"/m?attention={attention_id}"
    elif task_id:
        url = f"/m/tasks/{task_id}"
    else:
        url = "/m"
    return {
        "v": 1,
        "notification_id": str(row.id),
        "attention_id": attention_id,
        "task_id": task_id,
        "kind": str(row.kind or ""),
        "tag": f"ametrine:{row.id}",
        "title": push_title(locale),
        "url": url,
    }


def send_webpush(
    subscription_info: dict[str, Any],
    payload: dict[str, Any],
    config: dict[str, str],
) -> PushSendResult:
    """经 pywebpush 发送一条加密推送；只返回分类与状态码，不返回 response 正文。"""
    try:
        from pywebpush import WebPushException, webpush  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        return PushSendResult("retry", detail=f"pywebpush unavailable ({type(exc).__name__})")
    try:
        webpush(
            subscription_info=subscription_info,
            data=json.dumps(payload, ensure_ascii=False),
            vapid_private_key=config["private_key"],
            vapid_claims={"sub": config["subject"]},
            ttl=PUSH_TTL_SECONDS,
            timeout=PUSH_TIMEOUT_SECONDS,
        )
        return PushSendResult("sent", status_code=201)
    except WebPushException as exc:  # type: ignore[misc]
        response = getattr(exc, "response", None)
        code = getattr(response, "status_code", None)
        if code in (404, 410):
            return PushSendResult("gone", status_code=code, detail=f"endpoint gone ({code})")
        if code is not None and 400 <= code < 500 and code != 429:
            return PushSendResult(
                "permanent", status_code=code, detail=f"push rejected ({code})"
            )
        return PushSendResult(
            "retry",
            status_code=code,
            detail=f"push failed ({code or type(exc).__name__})",
        )
    except Exception as exc:  # noqa: BLE001
        return PushSendResult("retry", detail=f"push error ({type(exc).__name__})")


def send_expo_push(
    target: dict[str, Any],
    payload: dict[str, Any],
    config: dict[str, str],
) -> PushSendResult:
    """经 Expo Push API 发送一条通用最小载荷；只返回分类，不暴露 token/正文。"""
    token = str(target.get("token") or "").strip()
    if not token:
        return PushSendResult("permanent", detail="expo invalid token")
    message: dict[str, Any] = {
        "to": token,
        "title": str(payload.get("title") or PUSH_TITLE_ZH),
        "body": "",
        "data": {
            key: value
            for key, value in payload.items()
            if key != "title"
        },
        "sound": "default",
        "priority": "high",
        "ttl": PUSH_TTL_SECONDS,
    }
    if str(target.get("platform") or "").lower() == "android":
        message["channelId"] = AMY_ANDROID_CHANNEL
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    access_token = str(config.get("access_token") or "").strip()
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    url = str(config.get("url") or DEFAULT_EXPO_PUSH_URL)
    try:
        response = httpx.post(
            url, json=[message], headers=headers, timeout=PUSH_TIMEOUT_SECONDS
        )
    except Exception as exc:  # noqa: BLE001
        return PushSendResult("retry", detail=f"expo network error ({type(exc).__name__})")
    if response.status_code == 429 or response.status_code >= 500:
        return PushSendResult(
            "retry", status_code=response.status_code, detail=f"expo http ({response.status_code})"
        )
    if response.status_code >= 400:
        return PushSendResult(
            "permanent",
            status_code=response.status_code,
            detail=f"expo http ({response.status_code})",
        )
    try:
        body = response.json()
        data = body.get("data") if isinstance(body, dict) else None
        ticket = data[0] if isinstance(data, list) and data else data
    except Exception:  # noqa: BLE001
        return PushSendResult("retry", detail="expo invalid response")
    if not isinstance(ticket, dict):
        return PushSendResult("retry", detail="expo invalid response")
    if ticket.get("status") == "ok":
        return PushSendResult("sent", status_code=200)
    details = ticket.get("details") if isinstance(ticket.get("details"), dict) else {}
    error = str(details.get("error") or "")
    if error == "DeviceNotRegistered":
        return PushSendResult("gone", detail="device not registered")
    if error in ("MessageRateExceeded", "RateExceeded"):
        return PushSendResult("retry", detail="expo rate limited")
    if error in ("MessageTooBig", "MismatchSenderId", "InvalidCredentials"):
        return PushSendResult("permanent", detail=f"expo rejected ({error})")
    return PushSendResult("permanent", detail="expo rejected")


def retry_delay_seconds(attempts: int) -> int:
    return PUSH_RETRY_BASE_SECONDS * (2 ** max(0, int(attempts) - 1))


def mobile_push_seconds() -> float:
    raw = os.environ.get("AMETRINE_MOBILE_PUSH_SECONDS")
    if raw is None:
        try:
            return float(getattr(settings, "mobile_push_seconds", 5.0))
        except (TypeError, ValueError):
            return 5.0
    try:
        return float(raw)
    except ValueError:
        return 5.0


async def _materialize_deliveries(db: AsyncSession, now: datetime) -> int:
    cutoff = now - timedelta(hours=PUSH_NOTIFICATION_MAX_AGE_HOURS)
    notifications = list(
        (
            await db.execute(
                select(PaNotification)
                .where(
                    PaNotification.status == "pending",
                    PaNotification.created_at >= cutoff,
                )
                .order_by(PaNotification.created_at.asc(), PaNotification.id.asc())
                .limit(PUSH_BATCH_NOTIFICATIONS)
            )
        )
        .scalars()
        .all()
    )
    if not notifications:
        return 0
    existing = set(
        (
            await db.execute(
                select(MobilePushDelivery.notification_id).where(
                    MobilePushDelivery.notification_id.in_(
                        [row.id for row in notifications]
                    )
                )
            )
        )
        .scalars()
        .all()
    )
    created = 0
    for notif in notifications:
        if notif.id in existing:
            continue
        subs = list(
            (
                await db.execute(
                    select(MobilePushSubscription, MobileDevice)
                    .join(MobileDevice, MobileDevice.id == MobilePushSubscription.device_id)
                    .where(
                        MobileDevice.user_id == notif.user_id,
                        MobileDevice.revoked_at.is_(None),
                        MobilePushSubscription.disabled_at.is_(None),
                        MobilePushSubscription.created_at <= notif.created_at,
                    )
                )
            ).all()
        )
        for sub, device in subs:
            db.add(
                MobilePushDelivery(
                    notification_id=notif.id,
                    device_id=device.id,
                    subscription_id=sub.id,
                    token_id=None,
                    status="pending",
                    attempts=0,
                )
            )
            created += 1
        tokens = list(
            (
                await db.execute(
                    select(MobilePushToken, MobileDevice)
                    .join(MobileDevice, MobileDevice.id == MobilePushToken.device_id)
                    .where(
                        MobileDevice.user_id == notif.user_id,
                        MobileDevice.revoked_at.is_(None),
                        MobilePushToken.disabled_at.is_(None),
                        MobilePushToken.created_at <= notif.created_at,
                    )
                )
            ).all()
        )
        for token, device in tokens:
            db.add(
                MobilePushDelivery(
                    notification_id=notif.id,
                    device_id=device.id,
                    subscription_id=None,
                    token_id=token.id,
                    status="pending",
                    attempts=0,
                )
            )
            created += 1
    if created:
        await db.flush()
    return created


async def process_pending_push(
    db: AsyncSession,
    *,
    sender: Optional[
        Callable[[dict[str, Any], dict[str, Any], dict[str, str]], PushSendResult]
    ] = None,
    native_sender: Optional[
        Callable[[dict[str, Any], dict[str, Any], dict[str, str]], PushSendResult]
    ] = None,
    now: Optional[datetime] = None,
    config: Optional[dict[str, str]] = None,
    expo_config: Optional[dict[str, str]] = None,
) -> dict[str, int]:
    """一个投递批次：先生成缺失投递行，再处理到期的 pending 投递（Web Push + Expo）。"""
    web_cfg = config if config is not None else vapid_config()
    native_cfg = expo_config if expo_config is not None else expo_push_config()
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    web_send = sender or send_webpush
    native_send = native_sender or send_expo_push
    stats = {
        "materialized": await _materialize_deliveries(db, current),
        "processed": 0,
        "sent": 0,
        "failed": 0,
        "retried": 0,
        "skipped": 0,
    }
    cutoff = current - timedelta(hours=PUSH_NOTIFICATION_MAX_AGE_HOURS)
    rows = list(
        (
            await db.execute(
                select(
                    MobilePushDelivery,
                    PaNotification,
                    MobilePushSubscription,
                    MobilePushToken,
                    MobileDevice,
                )
                .join(
                    PaNotification,
                    PaNotification.id == MobilePushDelivery.notification_id,
                )
                .join(MobileDevice, MobileDevice.id == MobilePushDelivery.device_id)
                .outerjoin(
                    MobilePushSubscription,
                    MobilePushSubscription.id == MobilePushDelivery.subscription_id,
                )
                .outerjoin(
                    MobilePushToken,
                    MobilePushToken.id == MobilePushDelivery.token_id,
                )
                .where(MobilePushDelivery.status == "pending")
                .order_by(
                    MobilePushDelivery.created_at.asc(), MobilePushDelivery.id.asc()
                )
                .limit(PUSH_BATCH_DELIVERIES)
            )
        ).all()
    )
    for delivery, notif, sub, token, device in rows:
        if notif.status != "pending":
            delivery.status = "skipped"
            delivery.last_error = "notification not pending"
            stats["skipped"] += 1
            continue
        if device.revoked_at is not None:
            delivery.status = "skipped"
            delivery.last_error = "device revoked"
            stats["skipped"] += 1
            continue
        if sub is not None:
            target = sub
            if sub.disabled_at is not None:
                delivery.status = "skipped"
                delivery.last_error = "subscription disabled"
                stats["skipped"] += 1
                continue
            if web_cfg is None:
                delivery.status = "skipped"
                delivery.last_error = "web push not configured"
                stats["skipped"] += 1
                continue
        elif token is not None:
            target = token
            if token.disabled_at is not None:
                delivery.status = "skipped"
                delivery.last_error = "token disabled"
                stats["skipped"] += 1
                continue
        else:
            delivery.status = "skipped"
            delivery.last_error = "delivery target missing"
            stats["skipped"] += 1
            continue
        if notif.created_at is not None:
            notif_created = notif.created_at
            if notif_created.tzinfo is None:
                notif_created = notif_created.replace(tzinfo=timezone.utc)
            if notif_created < cutoff:
                delivery.status = "skipped"
                delivery.last_error = "notification expired"
                stats["skipped"] += 1
                continue
        next_at = delivery.next_attempt_at
        if next_at is not None and next_at.tzinfo is None:
            next_at = next_at.replace(tzinfo=timezone.utc)
        if next_at is not None and next_at > current:
            continue
        stats["processed"] += 1
        payload = build_push_payload(notif, target.locale)
        delivery.attempts = int(delivery.attempts or 0) + 1
        try:
            if sub is not None:
                subscription_info = {
                    "endpoint": sub.endpoint,
                    "keys": {"p256dh": sub.p256dh, "auth": sub.auth},
                }
                result = await anyio.to_thread.run_sync(
                    functools.partial(web_send, subscription_info, payload, web_cfg)
                )
            else:
                target_info = {"token": token.token, "platform": token.platform}
                result = await anyio.to_thread.run_sync(
                    functools.partial(native_send, target_info, payload, native_cfg)
                )
        except Exception as exc:  # noqa: BLE001
            result = PushSendResult("retry", detail=f"send error ({type(exc).__name__})")
        if not isinstance(result, PushSendResult):
            result = PushSendResult("retry", detail="send returned invalid result")
        if result.kind == "sent":
            delivery.status = "sent"
            delivery.sent_at = current
            delivery.next_attempt_at = None
            delivery.last_error = ""
            target.last_error = ""
            if notif.sent_at is None:
                notif.sent_at = current
            stats["sent"] += 1
        elif result.kind == "gone":
            delivery.status = "failed"
            delivery.last_error = result.detail[:200] or "push target gone"
            target.disabled_at = current
            target.last_error = result.detail[:200]
            stats["failed"] += 1
        elif result.kind == "permanent":
            delivery.status = "failed"
            delivery.last_error = result.detail[:200]
            stats["failed"] += 1
        else:
            delivery.last_error = (result.detail or "push failed")[:200]
            if delivery.attempts >= PUSH_MAX_ATTEMPTS:
                delivery.status = "failed"
                delivery.next_attempt_at = None
                stats["failed"] += 1
            else:
                delivery.next_attempt_at = current + timedelta(
                    seconds=retry_delay_seconds(delivery.attempts)
                )
                stats["retried"] += 1
    await db.commit()
    return stats


async def mobile_push_loop() -> None:
    while True:
        interval = mobile_push_seconds()
        if interval <= 0:
            return
        await asyncio.sleep(interval)
        try:
            from src.client import async_session  # noqa: PLC0415

            async with async_session() as db:
                stats = await process_pending_push(db)
                if stats.get("sent") or stats.get("failed"):
                    config_logger.info(
                        "mobile push batch sent=%s failed=%s retried=%s",
                        stats.get("sent"),
                        stats.get("failed"),
                        stats.get("retried"),
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 后台任务不许把应用带崩
            config_logger.warning("mobile push loop error: %s", type(exc).__name__)
