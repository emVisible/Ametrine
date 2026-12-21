"""Web Push：VAPID 配置、最小载荷投递与后台 worker。

边界：
* 载荷只含通用标题 + 路由 id/URL/tag，不含任务标题/正文/摘要/个人内容。
* 通知走既有 `PaNotification` outbox；撤回/回答后不再新增或继续投递。
* 未配置/配置无效时明确禁用，不伪造订阅或送达；日志不打印 endpoint/密钥。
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
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import settings
from src.middleware.logger import config_logger
from src.models import (
    MobileDevice,
    MobilePushDelivery,
    MobilePushSubscription,
    PaNotification,
)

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
    if cfg is None:
        return {"push_enabled": False, "vapid_public_key": None, "reason": reason}
    return {"push_enabled": True, "vapid_public_key": cfg["public_key"], "reason": "ok"}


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


async def _materialize_deliveries(
    db: AsyncSession, now: datetime, config: dict[str, str]
) -> int:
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
    now: Optional[datetime] = None,
    config: Optional[dict[str, str]] = None,
) -> dict[str, int]:
    """一个投递批次：先生成缺失投递行，再处理到期的 pending 投递。"""
    cfg = config if config is not None else vapid_config()
    if cfg is None:
        return {
            "materialized": 0,
            "processed": 0,
            "sent": 0,
            "failed": 0,
            "retried": 0,
            "skipped": 0,
        }
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    send = sender or send_webpush
    stats = {
        "materialized": await _materialize_deliveries(db, current, cfg),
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
                    MobileDevice,
                )
                .join(
                    PaNotification,
                    PaNotification.id == MobilePushDelivery.notification_id,
                )
                .join(
                    MobilePushSubscription,
                    MobilePushSubscription.id == MobilePushDelivery.subscription_id,
                )
                .join(MobileDevice, MobileDevice.id == MobilePushDelivery.device_id)
                .where(MobilePushDelivery.status == "pending")
                .order_by(
                    MobilePushDelivery.created_at.asc(), MobilePushDelivery.id.asc()
                )
                .limit(PUSH_BATCH_DELIVERIES)
            )
        ).all()
    )
    for delivery, notif, sub, device in rows:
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
        if sub.disabled_at is not None:
            delivery.status = "skipped"
            delivery.last_error = "subscription disabled"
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
        payload = build_push_payload(notif, sub.locale)
        subscription_info = {
            "endpoint": sub.endpoint,
            "keys": {"p256dh": sub.p256dh, "auth": sub.auth},
        }
        delivery.attempts = int(delivery.attempts or 0) + 1
        try:
            result = await anyio.to_thread.run_sync(
                functools.partial(send, subscription_info, payload, cfg)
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
            sub.last_error = ""
            if notif.sent_at is None:
                notif.sent_at = current
            stats["sent"] += 1
        elif result.kind == "gone":
            delivery.status = "failed"
            delivery.last_error = result.detail[:200] or "push endpoint gone"
            sub.disabled_at = current
            sub.last_error = result.detail[:200]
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
    if not push_enabled():
        return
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
