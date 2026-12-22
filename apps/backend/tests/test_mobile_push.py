"""Web Push 后端：VAPID 配置、订阅增删、最小载荷与投递 worker。"""

from __future__ import annotations

import asyncio
import base64
import json
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi import HTTPException
from py_vapid import Vapid
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.config import postgre_addr, settings
from src.mobile import push as push_module
from src.mobile.dto import PushSubscriptionIn, PushUnsubscribeIn
from src.mobile.service import MobileDeviceService, MobilePushService
from src.models import (
    Base,
    MobileDevice,
    MobilePushDelivery,
    MobilePushSubscription,
    PaNotification,
    PluginAudit,
    Role,
    User,
)


class FakeRedis:
    def __init__(self):
        self.data: dict[str, str] = {}
        self.ttl: dict[str, int] = {}

    def set(self, key, value, ex=None):
        self.data[key] = value
        if ex is not None:
            self.ttl[key] = int(ex)
        return True

    def getdel(self, key):
        return self.data.pop(key, None)

    def get(self, key):
        return self.data.get(key)

    def delete(self, key):
        self.data.pop(key, None)

    def incr(self, key):
        value = int(self.data.get(key) or 0) + 1
        self.data[key] = str(value)
        return value

    def expire(self, key, seconds):
        self.ttl[key] = int(seconds)


def _vapid() -> dict[str, str]:
    v = Vapid()
    v.generate_keys()
    pub = (
        base64.urlsafe_b64encode(
            v.public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
        )
        .rstrip(b"=")
        .decode()
    )
    priv = (
        base64.urlsafe_b64encode(
            v.private_key.private_numbers().private_value.to_bytes(32, "big")
        )
        .rstrip(b"=")
        .decode()
    )
    return {
        "public_key": pub,
        "private_key": priv,
        "subject": "mailto:test@example.com",
    }


def _apply_vapid(monkeypatch, cfg: dict[str, str]) -> None:
    monkeypatch.setattr(settings, "vapid_public_key", cfg["public_key"])
    monkeypatch.setattr(settings, "vapid_private_key", cfg["private_key"])
    monkeypatch.setattr(settings, "vapid_subject", cfg["subject"])


def _with_db(callback):
    schema = f"test_mobile_push_{uuid.uuid4().hex[:8]}"
    base = make_url(postgre_addr)
    admin = create_async_engine(base, poolclass=None)
    engine = create_async_engine(
        base,
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def run():
        async with admin.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        try:
            async with engine.begin() as conn:
                await conn.run_sync(
                    lambda sync_conn: Base.metadata.create_all(
                        sync_conn, checkfirst=False
                    )
                )
            return await callback(factory)
        finally:
            await engine.dispose()
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin.dispose()

    return asyncio.run(run())


async def _seed(factory):
    async with factory() as db:
        db.add(Role(id=1, name="user"))
        await db.flush()
        user = User(
            name=f"push-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)
        return user


def test_vapid_config_and_public_projection(monkeypatch):
    for key in ("VAPID_PUBLIC_KEY", "VAPID_PRIVATE_KEY", "VAPID_SUBJECT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(settings, "vapid_public_key", "")
    monkeypatch.setattr(settings, "vapid_private_key", "")
    monkeypatch.setattr(settings, "vapid_subject", "")
    assert push_module.vapid_config() is None
    assert push_module.push_enabled() is False
    disabled = push_module.public_push_config()
    assert disabled == {
        "push_enabled": False,
        "vapid_public_key": None,
        "reason": "not_configured",
        "native_push": {"provider": "expo", "enabled": True},
    }

    cfg = _vapid()
    _apply_vapid(monkeypatch, cfg)
    assert push_module.push_enabled() is True
    public = push_module.public_push_config()
    assert public["push_enabled"] is True
    assert public["vapid_public_key"] == cfg["public_key"]
    assert cfg["private_key"] not in json.dumps(public)

    monkeypatch.setattr(settings, "vapid_public_key", "not-a-key")
    assert push_module.vapid_config() is None
    assert push_module.public_push_config()["reason"] == "invalid_config"

    _apply_vapid(monkeypatch, {**cfg, "subject": "http://not-allowed"})
    assert push_module.public_push_config()["reason"] == "invalid_config"

    # 环境变量优先于配置对象（测试/覆盖用）
    _apply_vapid(monkeypatch, cfg)
    monkeypatch.setenv("VAPID_SUBJECT", "mailto:env@example.com")
    assert push_module.vapid_config()["subject"] == "mailto:env@example.com"


def test_push_payload_is_minimal():
    nid = uuid.uuid4()
    aid = uuid.uuid4()
    tid = uuid.uuid4()
    row = SimpleNamespace(
        id=nid,
        attention_id=aid,
        task_id=tid,
        kind="attention:approval",
        title="绝密任务标题",
        body="绝密正文与个人资料",
    )
    payload = push_module.build_push_payload(row, "zh-CN")
    assert payload == {
        "v": 1,
        "notification_id": str(nid),
        "attention_id": str(aid),
        "task_id": str(tid),
        "kind": "attention:approval",
        "tag": f"ametrine:{nid}",
        "title": push_module.PUSH_TITLE_ZH,
        "url": f"/m?attention={aid}",
    }
    payload_en = push_module.build_push_payload(row, "en-US")
    assert payload_en["title"] == push_module.PUSH_TITLE_EN
    encoded = json.dumps(payload, ensure_ascii=False)
    for forbidden in ("绝密", "Secret", "个人资料", "绝密任务标题", "绝密正文"):
        assert forbidden not in encoded
    task_only = push_module.build_push_payload(
        SimpleNamespace(id=nid, attention_id=None, task_id=tid, kind="attention", title="x", body="y"),
        "zh-CN",
    )
    assert task_only["url"] == f"/m/tasks/{tid}"
    bare = push_module.build_push_payload(
        SimpleNamespace(id=nid, attention_id=None, task_id=None, kind="generic", title="x", body="y"),
        "zh-CN",
    )
    assert bare["url"] == "/m"


def test_send_webpush_wrapper_maps_status_without_leaking_details(monkeypatch):
    calls: list[dict] = []

    def fake_ok(**kwargs):
        calls.append(kwargs)
        return True

    import pywebpush

    monkeypatch.setattr(pywebpush, "webpush", fake_ok)
    cfg = {"public_key": "pub", "private_key": "priv", "subject": "mailto:t@e"}
    sub = {
        "endpoint": "https://push.example/secret-endpoint",
        "keys": {"p256dh": "pk", "auth": "auth"},
    }
    payload = {"title": "Ametrine 有待你处理的事项", "url": "/m"}
    result = push_module.send_webpush(sub, payload, cfg)
    assert result.kind == "sent"
    assert calls[0]["vapid_private_key"] == "priv"
    assert calls[0]["vapid_claims"] == {"sub": "mailto:t@e"}
    assert calls[0]["ttl"] == push_module.PUSH_TTL_SECONDS
    assert calls[0]["timeout"] == push_module.PUSH_TIMEOUT_SECONDS
    assert calls[0]["subscription_info"] == sub

    def raise_for(code: int):
        def _raise(**kwargs):
            raise pywebpush.WebPushException(
                f"secret-endpoint failure body {code}",
                response=SimpleNamespace(status_code=code),
            )

        return _raise

    for code, expected in ((410, "gone"), (404, "gone"), (400, "permanent"), (403, "permanent")):
        monkeypatch.setattr(pywebpush, "webpush", raise_for(code))
        res = push_module.send_webpush(sub, payload, cfg)
        assert res.kind == expected
        assert res.status_code == code
        assert "secret-endpoint" not in res.detail
        assert "secret" not in res.detail

    for code, expected in ((429, "retry"), (500, "retry"), (503, "retry")):
        monkeypatch.setattr(pywebpush, "webpush", raise_for(code))
        res = push_module.send_webpush(sub, payload, cfg)
        assert res.kind == expected
        assert "secret" not in res.detail


def test_push_worker_disabled_loop_returns(monkeypatch):
    for key in ("VAPID_PUBLIC_KEY", "VAPID_PRIVATE_KEY", "VAPID_SUBJECT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(settings, "vapid_public_key", "")
    monkeypatch.setattr(settings, "vapid_private_key", "")
    monkeypatch.setattr(settings, "vapid_subject", "")
    # 原生推送独立于 VAPID：间隔 <=0 时循环退出；未配置 VAPID 时 Web 目标被跳过而不是拖垮 native。
    monkeypatch.setattr(settings, "mobile_push_seconds", 0.0)
    asyncio.run(asyncio.wait_for(push_module.mobile_push_loop(), 1.0))


def test_push_subscription_crud_and_audit():
    async def run(factory):
        user = await _seed(factory)
        redis = FakeRedis()
        async with factory() as db:
            user = await db.get(User, user.id)
            svc = MobileDeviceService(db, redis)
            code = (await svc.create_pairing_code(user))["code"]
            pair = await svc.pair_device(code, "Phone", "10.3.3.1")
            device = await db.get(MobileDevice, uuid.UUID(pair["device"]["id"]))
            push = MobilePushService(db)
            body = PushSubscriptionIn(
                endpoint="https://push.example/send/abc",
                p256dh="p256dh-value",
                auth="auth-value",
                locale="en-US",
            )
            out = await push.subscribe(user, device, body)
            assert out["locale"] == "en"
            assert "endpoint" not in json.dumps(out)
            assert "p256dh" not in json.dumps(out)
            assert "auth" not in json.dumps(out)
            rows = (
                await db.execute(select(MobilePushSubscription))
            ).scalars().all()
            assert len(rows) == 1
            assert rows[0].endpoint == body.endpoint
            assert rows[0].p256dh == "p256dh-value"

            # 同设备同 endpoint 更新而非重复
            again = PushSubscriptionIn(
                endpoint=body.endpoint,
                p256dh="p256dh-2",
                auth="auth-2",
                locale="zh-CN",
            )
            await push.subscribe(user, device, again)
            rows = (
                await db.execute(select(MobilePushSubscription))
            ).scalars().all()
            assert len(rows) == 1
            assert rows[0].p256dh == "p256dh-2" and rows[0].locale == "zh-CN"

            for bad_endpoint in (
                "http://push.example/x",
                "not a url",
                "ftp://example.com/x",
            ):
                with pytest.raises(HTTPException) as bad:
                    await push.subscribe(
                        user,
                        device,
                        PushSubscriptionIn(
                            endpoint=bad_endpoint, p256dh="p", auth="a"
                        ),
                    )
                assert bad.value.status_code == 422

            other_device = MobileDevice(
                user_id=user.id,
                name="Other",
                token_hash="f" * 64,
                token_version=0,
            )
            db.add(other_device)
            await db.commit()
            await db.refresh(other_device)
            with pytest.raises(HTTPException) as foreign:
                await push.unsubscribe(user, other_device, body.endpoint)
            assert foreign.value.status_code == 404

            unsub = await push.unsubscribe(user, device, body.endpoint)
            assert unsub["ok"] is True
            assert (
                await db.execute(select(MobilePushSubscription))
            ).scalars().all() == []
            audits = (
                await db.execute(
                    select(PluginAudit)
                    .where(PluginAudit.profile == "mobile")
                    .order_by(PluginAudit.id.asc())
                )
            ).scalars().all()
            actions = [a.action for a in audits]
            assert actions.count("push_subscribe") == 2
            assert actions.count("push_unsubscribe") == 1
            for audit in audits:
                if audit.action.startswith("push_"):
                    assert "push.example" not in json.dumps(audit.detail)
                    assert "p256dh" not in json.dumps(audit.detail)

    _with_db(run)


def test_push_worker_delivery_dedupe_retry_gone_and_withdraw():
    async def run(factory):
        user = await _seed(factory)
        cfg = {"public_key": "pub", "private_key": "priv", "subject": "mailto:t@e"}
        now = datetime.now(timezone.utc).replace(microsecond=0)
        async with factory() as db:
            user = await db.get(User, user.id)
            device = MobileDevice(
                user_id=user.id,
                name="Phone",
                token_hash="a" * 64,
                token_version=0,
            )
            db.add(device)
            await db.flush()
            sub = MobilePushSubscription(
                device_id=device.id,
                endpoint="https://push.example/sub/1",
                p256dh="pk",
                auth="auth",
                locale="zh-CN",
                created_at=now - timedelta(minutes=5),
            )
            db.add(sub)
            await db.commit()
            device_id, sub_id = device.id, sub.id

            async def add_notification() -> PaNotification:
                row = PaNotification(
                    user_id=user.id,
                    kind="attention:approval",
                    dedupe_key=f"attention:{uuid.uuid4()}",
                    status="pending",
                    title="Task title that must not leak",
                    body="Body that must not leak",
                    payload={"attention_id": "x"},
                    created_at=now,
                )
                db.add(row)
                await db.commit()
                await db.refresh(row)
                return row

            notif = await add_notification()
            sent: list[tuple[dict, dict, dict]] = []

            def ok_sender(subscription_info, payload, config):
                sent.append((subscription_info, payload, config))
                return push_module.PushSendResult("sent")

            stats = await push_module.process_pending_push(
                db, sender=ok_sender, config=cfg, now=now
            )
            assert stats["materialized"] == 1
            assert stats["sent"] == 1
            deliveries = (await db.execute(select(MobilePushDelivery))).scalars().all()
            assert len(deliveries) == 1
            d = deliveries[0]
            assert d.status == "sent" and d.attempts == 1 and d.sent_at is not None
            refreshed = await db.get(PaNotification, notif.id)
            assert refreshed.sent_at is not None and refreshed.status == "pending"
            assert len(sent) == 1
            sub_info, payload, passed_cfg = sent[0]
            assert sub_info == {
                "endpoint": "https://push.example/sub/1",
                "keys": {"p256dh": "pk", "auth": "auth"},
            }
            assert passed_cfg == cfg
            encoded = json.dumps(payload, ensure_ascii=False)
            assert "Task title" not in encoded and "Body" not in encoded
            assert payload["url"].startswith("/m")

            # 同一通知不重复投递；新订阅晚于通知创建也不补发
            stats2 = await push_module.process_pending_push(
                db, sender=ok_sender, config=cfg, now=now + timedelta(seconds=5)
            )
            assert stats2["sent"] == 0 and len(sent) == 1
            late_sub = MobilePushSubscription(
                device_id=device_id,
                endpoint="https://push.example/sub/late",
                p256dh="pk",
                auth="auth",
                locale="zh-CN",
                created_at=now + timedelta(seconds=10),
            )
            db.add(late_sub)
            await db.commit()
            stats3 = await push_module.process_pending_push(
                db, sender=ok_sender, config=cfg, now=now + timedelta(seconds=20)
            )
            assert stats3["materialized"] == 0 and len(sent) == 1

            # 新通知 + 重试 → 到时间才重发；达到 3 次后 failed
            notif2 = await add_notification()
            attempts: list[dict] = []

            def retry_then_ok(subscription_info, payload, config):
                attempts.append(payload)
                if len(attempts) == 1:
                    return push_module.PushSendResult("retry", status_code=503, detail="temporary")
                return push_module.PushSendResult("sent")

            t1 = now + timedelta(minutes=1)
            stats_retry = await push_module.process_pending_push(
                db, sender=retry_then_ok, config=cfg, now=t1
            )
            assert stats_retry["retried"] == 1 and stats_retry["sent"] == 0
            # 注意：上一步还会给已有 pending 通知（notif）没有 delivery? 已有，不会重发
            d2 = (
                await db.execute(
                    select(MobilePushDelivery).where(
                        MobilePushDelivery.notification_id == notif2.id,
                        MobilePushDelivery.subscription_id == sub_id,
                    )
                )
            ).scalar_one()
            assert d2.status == "pending" and d2.attempts == 1
            assert d2.next_attempt_at == t1 + timedelta(seconds=30)
            stats_early = await push_module.process_pending_push(
                db, sender=retry_then_ok, config=cfg, now=t1 + timedelta(seconds=10)
            )
            assert stats_early["processed"] == 0
            stats_ok = await push_module.process_pending_push(
                db, sender=retry_then_ok, config=cfg, now=t1 + timedelta(seconds=31)
            )
            assert stats_ok["sent"] == 1
            await db.refresh(d2)
            assert d2.status == "sent" and d2.attempts == 2

            # 始终瞬时失败 → 3 次后 failed，不再处理
            notif3 = await add_notification()
            always_retry = lambda *_args: push_module.PushSendResult("retry", detail="down")
            t2 = now + timedelta(minutes=5)
            for idx in range(3):
                await push_module.process_pending_push(
                    db,
                    sender=always_retry,
                    config=cfg,
                    now=t2 + timedelta(seconds=idx * 100),
                )
            d3 = (
                await db.execute(
                    select(MobilePushDelivery).where(
                        MobilePushDelivery.notification_id == notif3.id
                    )
                )
            ).scalar_one()
            assert d3.status == "failed" and d3.attempts == 3 and "down" in d3.last_error
            stats_done = await push_module.process_pending_push(
                db,
                sender=always_retry,
                config=cfg,
                now=t2 + timedelta(seconds=1000),
            )
            assert stats_done["processed"] == 0

            # 410 gone → 订阅停用，失败可见
            notif4 = await add_notification()
            gone_sender = lambda *_args: push_module.PushSendResult("gone", status_code=410, detail="endpoint gone (410)")
            # 先新增第二个仍活跃的订阅，避免唯一订阅被停用后无法验证
            sub2 = MobilePushSubscription(
                device_id=device_id,
                endpoint="https://push.example/sub/2",
                p256dh="pk",
                auth="auth",
                locale="zh-CN",
                created_at=now - timedelta(minutes=4),
            )
            db.add(sub2)
            await db.commit()
            await db.refresh(sub2)

            def selective_gone(subscription_info, payload, config):
                if subscription_info["endpoint"].endswith("/sub/1"):
                    return push_module.PushSendResult("gone", status_code=410, detail="endpoint gone (410)")
                return push_module.PushSendResult("sent")

            await push_module.process_pending_push(
                db, sender=selective_gone, config=cfg, now=now + timedelta(minutes=8)
            )
            await db.refresh(sub)
            assert sub.disabled_at is not None and "gone" in sub.last_error
            gone_delivery = (
                await db.execute(
                    select(MobilePushDelivery).where(
                        MobilePushDelivery.notification_id == notif4.id,
                        MobilePushDelivery.subscription_id == sub_id,
                    )
                )
            ).scalar_one()
            assert gone_delivery.status == "failed"
            assert gone_delivery.last_error == "endpoint gone (410)"
            sent2 = (
                await db.execute(
                    select(MobilePushDelivery).where(
                        MobilePushDelivery.notification_id == notif4.id,
                        MobilePushDelivery.subscription_id == sub2.id,
                    )
                )
            ).scalar_one()
            assert sent2.status == "sent"

            # 撤回：既有 pending 投递被跳过；撤回后的通知不再新增投递
            notif5 = await add_notification()
            await push_module.process_pending_push(
                db, sender=lambda *_a: push_module.PushSendResult("retry", detail="hold"), config=cfg, now=now + timedelta(minutes=9)
            )
            # 上面一次把 sub2 对 notif5 的投递设为 pending 且 next_attempt
            row5 = await db.get(PaNotification, notif5.id)
            row5.status = "withdrawn"
            await db.commit()
            calls: list[str] = []
            await push_module.process_pending_push(
                db,
                sender=lambda info, *_a: (calls.append(info["endpoint"]), push_module.PushSendResult("sent"))[1],
                config=cfg,
                now=now + timedelta(minutes=20),
            )
            assert calls == []
            d5s = (
                await db.execute(
                    select(MobilePushDelivery).where(
                        MobilePushDelivery.notification_id == notif5.id
                    )
                )
            ).scalars().all()
            assert d5s and all(row.status == "skipped" for row in d5s)

            notif6 = PaNotification(
                user_id=user.id,
                kind="attention:question",
                dedupe_key=f"attention:{uuid.uuid4()}",
                status="withdrawn",
                title="Withdrawn before dispatch",
                body="secret",
                payload={},
                created_at=now + timedelta(minutes=15),
            )
            db.add(notif6)
            await db.commit()
            before = len((await db.execute(select(MobilePushDelivery))).scalars().all())
            await push_module.process_pending_push(
                db, sender=ok_sender, config=cfg, now=now + timedelta(minutes=30)
            )
            after = len((await db.execute(select(MobilePushDelivery))).scalars().all())
            assert after == before

            # 未配置 VAPID：worker 不发送
            stats_disabled = await push_module.process_pending_push(
                db, sender=ok_sender, config=None, now=now
            )
            assert stats_disabled["processed"] == 0 and stats_disabled["sent"] == 0

    _with_db(run)
