"""Amy (Expo) 原生推送：token 域、二维码、Expo 发送与双通道 worker。"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.config import postgre_addr, settings
from src.mobile import push as push_module
from src.mobile import service as mobile_service
from src.mobile.dto import NativePushTokenIn
from src.mobile.service import MobileDeviceService, MobilePushService
from src.models import (
    Base,
    MobileDevice,
    MobilePushDelivery,
    MobilePushSubscription,
    MobilePushToken,
    PaNotification,
    PluginAudit,
    Role,
    User,
)


def _with_db(callback):
    schema = f"test_amy_push_{uuid.uuid4().hex[:8]}"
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


async def _seed_user_devices(factory):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    async with factory() as db:
        db.add(Role(id=1, name="user"))
        user = User(
            name=f"amy-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
        )
        db.add(user)
        await db.flush()
        d1 = MobileDevice(
            user_id=user.id,
            name="Phone Web",
            token_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            token_version=0,
        )
        d2 = MobileDevice(
            user_id=user.id,
            name="Amy iPhone",
            token_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            token_version=0,
        )
        db.add_all([d1, d2])
        await db.commit()
        for row in (user, d1, d2):
            await db.refresh(row)
        return SimpleNamespace(user=user, device1=d1, device2=d2, now=now)


class _MiniRedis:
    def __init__(self):
        self.data: dict[str, str] = {}

    def set(self, key, value, ex=None):
        self.data[key] = value
        return True

    def get(self, key):
        return self.data.get(key)

    def delete(self, key):
        self.data.pop(key, None)
        return 1

    def incr(self, key):
        value = int(self.data.get(key) or 0) + 1
        self.data[key] = str(value)
        return value

    def expire(self, key, seconds):
        return True

    def getdel(self, key):
        return self.data.pop(key, None)


def test_native_token_dto_and_config_independent_of_vapid(monkeypatch):
    with pytest.raises(ValidationError):
        NativePushTokenIn(token="not-a-push-token", platform="ios")
    with pytest.raises(ValidationError):
        NativePushTokenIn(token="ExponentPushToken[bad space]", platform="ios")
    with pytest.raises(ValidationError):
        NativePushTokenIn(token="ExponentPushToken[ok]", platform="web")
    assert NativePushTokenIn(token="ExpoPushToken[ok-1]", platform="android").provider == "expo"

    for key in ("VAPID_PUBLIC_KEY", "VAPID_PRIVATE_KEY", "VAPID_SUBJECT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(settings, "vapid_public_key", "")
    monkeypatch.setattr(settings, "vapid_private_key", "")
    monkeypatch.setattr(settings, "vapid_subject", "")
    cfg = push_module.public_push_config()
    assert cfg["push_enabled"] is False
    assert cfg["native_push"] == {"provider": "expo", "enabled": True}


def test_native_token_crud_audit_reassign_and_revoke_cascade():
    async def run(factory):
        seed = await _seed_user_devices(factory)
        token_str = f"ExponentPushToken[{uuid.uuid4().hex[:16]}]"
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            d1 = await db.get(MobileDevice, seed.device1.id)
            d2 = await db.get(MobileDevice, seed.device2.id)
            push = MobilePushService(db)
            out = await push.subscribe_native(
                user,
                d1,
                NativePushTokenIn(
                    provider="expo", token=token_str, platform="ios", locale="en-US"
                ),
            )
            assert out["provider"] == "expo" and out["platform"] == "ios"
            assert out["locale"] == "en"
            assert token_str not in json.dumps(out)
            rows = (await db.execute(select(MobilePushToken))).scalars().all()
            assert len(rows) == 1
            assert rows[0].token == token_str and rows[0].device_id == d1.id
            token_id = rows[0].id

            # 同 token 重新绑定到新设备：仍只有一行
            out2 = await push.subscribe_native(
                user,
                d2,
                NativePushTokenIn(
                    provider="expo", token=token_str, platform="android", locale="zh-CN"
                ),
            )
            rows = (await db.execute(select(MobilePushToken))).scalars().all()
            assert len(rows) == 1 and rows[0].device_id == d2.id
            assert rows[0].platform == "android" and out2["locale"] == "zh-CN"

            devices = await MobileDeviceService(db).list_devices(user)
            by_id = {d["id"]: d for d in devices}
            assert by_id[str(d1.id)]["push_tokens"] == 0
            assert by_id[str(d2.id)]["push_tokens"] == 1

            audits = (
                await db.execute(
                    select(PluginAudit).where(
                        PluginAudit.profile == "mobile",
                        PluginAudit.action == "push_token_register",
                    )
                )
            ).scalars().all()
            assert len(audits) == 2
            for audit in audits:
                assert token_str not in json.dumps(audit.detail)
                assert audit.detail["token_id"] == str(token_id)

            with pytest.raises(HTTPException) as foreign:
                await push.unsubscribe_native(user, d1, token_str)
            assert foreign.value.status_code == 404
            unsub = await push.unsubscribe_native(user, d2, token_str)
            assert unsub["ok"] is True
            assert (await db.execute(select(MobilePushToken))).scalars().all() == []

            # 重新登记，撤销设备级联清理 token（以及其投递记录）
            await push.subscribe_native(
                user,
                d2,
                NativePushTokenIn(provider="expo", token=token_str, platform="ios"),
            )
            tok = (await db.execute(select(MobilePushToken))).scalar_one()
            delivery = MobilePushDelivery(
                notification_id=uuid.uuid4(),
                device_id=d2.id,
                subscription_id=None,
                token_id=tok.id,
                status="pending",
                attempts=0,
            )
            # notification_id 无 FK 约束失败则忽略——这里用真实通知
            notif = PaNotification(
                user_id=user.id,
                kind="attention:approval",
                dedupe_key=f"amy-{uuid.uuid4()}",
                status="pending",
                title="t",
                body="b",
                payload={},
            )
            db.add(notif)
            await db.flush()
            delivery.notification_id = notif.id
            db.add(delivery)
            await db.commit()
            await MobileDeviceService(db).revoke_device(user, str(d2.id))
            assert (await db.execute(select(MobilePushToken))).scalars().all() == []
            assert (await db.execute(select(MobilePushDelivery))).scalars().all() == []

    _with_db(run)


def test_pairing_code_base_url_override_and_default(monkeypatch):
    async def run(factory):
        seed = await _seed_user_devices(factory)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            svc = MobileDeviceService(db, _MiniRedis())
            monkeypatch.setattr(settings, "mobile_public_url", "")
            assert mobile_service.default_pairing_base_url() == "http://localhost:3000"
            out = await svc.create_pairing_code(user, base_url="http://localhost:3000")
            assert (
                out["pair_url"]
                == f"http://localhost:3000/m/pair?code={out['code']}"
            )
            assert out["qr_svg"] and out["qr_svg"].lstrip().startswith("<svg")

            out2 = await svc.create_pairing_code(
                user, base_url="https://amy.example.ts.net/"
            )
            assert (
                out2["pair_url"]
                == f"https://amy.example.ts.net/m/pair?code={out2['code']}"
            )
            out3 = await svc.create_pairing_code(
                user, base_url="http://192.168.1.20:3000"
            )
            assert out3["pair_url"].startswith("http://192.168.1.20:3000/m/pair?code=")
            with pytest.raises(HTTPException) as bad:
                await svc.create_pairing_code(user, base_url="http://example.com")
            assert bad.value.status_code == 422
            monkeypatch.setattr(
                settings, "mobile_public_url", "https://configured.example"
            )
            assert (
                mobile_service.default_pairing_base_url()
                == "https://configured.example"
            )

    _with_db(run)


def test_pairing_code_returns_qr_only_with_public_url(monkeypatch):
    async def run(factory):
        seed = await _seed_user_devices(factory)
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            svc = MobileDeviceService(db, _MiniRedis())
            monkeypatch.setattr(settings, "mobile_public_url", "")
            code = await svc.create_pairing_code(user)
            assert code["pair_url"] is None and code["qr_svg"] is None
            monkeypatch.setattr(settings, "mobile_public_url", "https://amy.example.ts.net")
            code2 = await svc.create_pairing_code(user)
            assert code2["pair_url"].startswith("https://amy.example.ts.net/m/pair?code=")
            assert code2["qr_svg"].lstrip().startswith("<svg")

    _with_db(run)


class _FakeResponse:
    def __init__(self, status_code: int = 200, body=None):
        self.status_code = status_code
        self._body = body

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


def test_send_expo_push_request_and_status_mapping(monkeypatch):
    calls: list[dict] = []

    def fake_post(url, **kwargs):
        calls.append({"url": url, **kwargs})
        return _FakeResponse(200, {"data": [{"status": "ok", "id": "ticket-1"}]})

    monkeypatch.setattr(httpx, "post", fake_post)
    cfg = {"url": "https://expo.test/push", "access_token": "expo-secret"}
    row = SimpleNamespace(
        id=uuid.uuid4(),
        attention_id=uuid.uuid4(),
        task_id=uuid.uuid4(),
        kind="attention:approval",
        title="SECRET_TASK_TITLE",
        body="SECRET_BODY_TEXT",
    )
    payload = push_module.build_push_payload(row, "zh-CN")
    target = {"token": "ExponentPushToken[amy-1]", "platform": "android"}
    result = push_module.send_expo_push(target, payload, cfg)
    assert result.kind == "sent"
    call = calls[0]
    assert call["url"] == "https://expo.test/push"
    assert call["headers"]["Authorization"] == "Bearer expo-secret"
    assert call["headers"]["Content-Type"] == "application/json"
    assert call["timeout"] == push_module.PUSH_TIMEOUT_SECONDS
    body = json.dumps(call["json"], ensure_ascii=False)
    assert "SECRET_TASK_TITLE" not in body and "SECRET_BODY_TEXT" not in body
    message = call["json"][0]
    assert message["to"] == "ExponentPushToken[amy-1]"
    assert message["title"] == push_module.PUSH_TITLE_ZH
    assert message["body"] == ""
    assert message["channelId"] == push_module.AMY_ANDROID_CHANNEL
    assert message["sound"] == "default" and message["priority"] == "high"
    assert message["ttl"] == push_module.PUSH_TTL_SECONDS
    assert message["data"]["attention_id"] == str(row.attention_id)
    assert message["data"]["task_id"] == str(row.task_id)
    assert message["data"]["url"].startswith("/m?attention=")
    assert message["data"]["tag"] == f"ametrine:{row.id}"

    # iOS 不带 Android channelId；无 access token 时无 Authorization
    calls.clear()
    monkeypatch.setattr(
        httpx, "post", lambda url, **kwargs: (calls.append({"url": url, **kwargs}), _FakeResponse(200, {"data": [{"status": "ok"}]}))[1]
    )
    push_module.send_expo_push(
        {"token": "ExponentPushToken[amy-2]", "platform": "ios"},
        payload,
        {"url": "https://expo.test/push", "access_token": ""},
    )
    assert "channelId" not in calls[0]["json"][0]
    assert "Authorization" not in calls[0]["headers"]

    token = "ExponentPushToken[secret-token-value]"
    cases = [
        (_FakeResponse(200, {"data": [{"status": "error", "details": {"error": "DeviceNotRegistered"}}]}), "gone"),
        (_FakeResponse(200, {"data": [{"status": "error", "details": {"error": "MessageRateExceeded"}}]}), "retry"),
        (_FakeResponse(200, {"data": [{"status": "error", "details": {"error": "MessageTooBig"}}]}), "permanent"),
        (_FakeResponse(200, {"data": [{"status": "error", "details": {"error": "MismatchSenderId"}}]}), "permanent"),
        (_FakeResponse(200, {"data": [{"status": "error", "details": {"error": "Mystery"}}]}), "permanent"),
        (_FakeResponse(429, {}), "retry"),
        (_FakeResponse(503, {}), "retry"),
        (_FakeResponse(401, {}), "permanent"),
        (_FakeResponse(200, {"data": []}), "retry"),
        (_FakeResponse(200, ValueError("bad json")), "retry"),
    ]
    for response, expected in cases:
        monkeypatch.setattr(httpx, "post", lambda url, **kwargs: response)
        res = push_module.send_expo_push(
            {"token": token, "platform": "ios"}, payload, cfg
        )
        assert res.kind == expected, (response.status_code, response._body)
        assert token not in res.detail and "secret-token-value" not in res.detail

    def boom(*_args, **_kwargs):
        raise httpx.ConnectError("network down")

    monkeypatch.setattr(httpx, "post", boom)
    res = push_module.send_expo_push({"token": token, "platform": "ios"}, payload, cfg)
    assert res.kind == "retry" and token not in res.detail


def test_worker_delivers_web_and_native_minimal_and_handles_native_gone_retry(monkeypatch):
    for key in ("VAPID_PUBLIC_KEY", "VAPID_PRIVATE_KEY", "VAPID_SUBJECT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(settings, "vapid_public_key", "")
    monkeypatch.setattr(settings, "vapid_private_key", "")
    monkeypatch.setattr(settings, "vapid_subject", "")

    async def run(factory):
        seed = await _seed_user_devices(factory)
        now = seed.now
        async with factory() as db:
            user = await db.get(User, seed.user.id)
            d1 = await db.get(MobileDevice, seed.device1.id)
            d2 = await db.get(MobileDevice, seed.device2.id)
            sub = MobilePushSubscription(
                device_id=d1.id,
                endpoint="https://push.example/web",
                p256dh="pk",
                auth="auth",
                locale="zh-CN",
                created_at=now - timedelta(minutes=5),
            )
            token = MobilePushToken(
                device_id=d2.id,
                provider="expo",
                token="ExponentPushToken[worker-1]",
                platform="ios",
                locale="zh-CN",
                created_at=now - timedelta(minutes=5),
            )
            db.add_all([sub, token])
            await db.commit()
            sub_id, token_id = sub.id, token.id

            notif = PaNotification(
                user_id=user.id,
                kind="attention:approval",
                dedupe_key=f"attention:{uuid.uuid4()}",
                status="pending",
                title="SECRET_TITLE",
                body="SECRET_BODY",
                payload={"attention_id": "secret"},
                created_at=now,
            )
            db.add(notif)
            await db.commit()
            await db.refresh(notif)

            web_sent: list[dict] = []
            native_sent: list[tuple[dict, dict, dict]] = []

            def web_sender(info, payload, cfg):
                web_sent.append(payload)
                return push_module.PushSendResult("sent")

            def native_sender(target, payload, cfg):
                native_sent.append((target, payload, cfg))
                return push_module.PushSendResult("sent")

            cfg = {"public_key": "pub", "private_key": "priv", "subject": "mailto:t@e"}
            expo_cfg = {"url": "https://expo.test/push", "access_token": ""}
            stats = await push_module.process_pending_push(
                db,
                sender=web_sender,
                native_sender=native_sender,
                config=cfg,
                expo_config=expo_cfg,
                now=now,
            )
            assert stats["materialized"] == 2
            assert stats["processed"] == 2 and stats["sent"] == 2
            deliveries = (await db.execute(select(MobilePushDelivery))).scalars().all()
            assert len(deliveries) == 2
            assert all(d.status == "sent" and d.attempts == 1 for d in deliveries)
            by_sub = [d for d in deliveries if d.subscription_id is not None]
            by_tok = [d for d in deliveries if d.token_id is not None]
            assert len(by_sub) == 1 and by_sub[0].token_id is None
            assert len(by_tok) == 1 and by_tok[0].subscription_id is None
            assert by_sub[0].subscription_id == sub_id and by_tok[0].token_id == token_id
            assert len(web_sent) == 1 and len(native_sent) == 1
            target, payload, passed_cfg = native_sent[0]
            assert target == {
                "token": "ExponentPushToken[worker-1]",
                "platform": "ios",
            }
            assert passed_cfg == expo_cfg
            encoded = json.dumps(payload, ensure_ascii=False)
            assert "SECRET_TITLE" not in encoded and "SECRET_BODY" not in encoded
            assert payload["title"] == push_module.PUSH_TITLE_ZH
            refreshed = await db.get(PaNotification, notif.id)
            assert refreshed.sent_at is not None and refreshed.status == "pending"

            # 原生独立于 VAPID：新通知在 VAPID 未配置时仍能发原生；Web 目标被明确跳过
            notif2 = PaNotification(
                user_id=user.id,
                kind="attention:question",
                dedupe_key=f"attention:{uuid.uuid4()}",
                status="pending",
                title="SECRET_TITLE_2",
                body="SECRET_BODY_2",
                payload={},
                created_at=now + timedelta(seconds=1),
            )
            db.add(notif2)
            await db.commit()
            await db.refresh(notif2)
            sent2: list[dict] = []
            stats2 = await push_module.process_pending_push(
                db,
                sender=lambda *_: (_ for _ in ()).throw(AssertionError("web should skip")),
                native_sender=lambda target, payload, cfg: (sent2.append(payload), push_module.PushSendResult("sent"))[1],
                config=None,
                expo_config=expo_cfg,
                now=now + timedelta(seconds=2),
            )
            assert stats2["sent"] == 1 and stats2["skipped"] >= 1
            assert len(sent2) == 1 and "SECRET_TITLE_2" not in json.dumps(sent2[0], ensure_ascii=False)
            skipped_web = (
                await db.execute(
                    select(MobilePushDelivery).where(
                        MobilePushDelivery.notification_id == notif2.id,
                        MobilePushDelivery.subscription_id.is_not(None),
                    )
                )
            ).scalar_one()
            assert skipped_web.status == "skipped"
            assert skipped_web.last_error == "web push not configured"

            # DeviceNotRegistered → gone：停用 token；重试 → 到期后才重发
            notif3 = PaNotification(
                user_id=user.id,
                kind="attention:approval",
                dedupe_key=f"attention:{uuid.uuid4()}",
                status="pending",
                title="SECRET_TITLE_3",
                body="SECRET_BODY_3",
                payload={},
                created_at=now + timedelta(seconds=3),
            )
            db.add(notif3)
            await db.commit()
            await db.refresh(notif3)
            gone = await push_module.process_pending_push(
                db,
                config=None,
                expo_config=expo_cfg,
                native_sender=lambda *_args: push_module.PushSendResult("gone", detail="device not registered"),
                now=now + timedelta(seconds=4),
            )
            assert gone["failed"] == 1
            tok = await db.get(MobilePushToken, token_id)
            assert tok.disabled_at is not None
            d3 = (
                await db.execute(
                    select(MobilePushDelivery).where(
                        MobilePushDelivery.notification_id == notif3.id,
                        MobilePushDelivery.token_id == token_id,
                    )
                )
            ).scalar_one()
            assert d3.status == "failed" and "not registered" in d3.last_error

            # 重新启用 token 测 retry → 退避后 sent
            tok.disabled_at = None
            await db.commit()
            notif4 = PaNotification(
                user_id=user.id,
                kind="attention:question",
                dedupe_key=f"attention:{uuid.uuid4()}",
                status="pending",
                title="SECRET_TITLE_4",
                body="SECRET_BODY_4",
                payload={},
                created_at=now + timedelta(seconds=5),
            )
            db.add(notif4)
            await db.commit()
            await db.refresh(notif4)
            attempts: list[datetime] = []

            def flaky(target, payload, cfg):
                attempts.append(now)
                if len(attempts) == 1:
                    return push_module.PushSendResult("retry", detail="temporary")
                return push_module.PushSendResult("sent")

            t0 = now + timedelta(seconds=10)
            r1 = await push_module.process_pending_push(
                db,
                config=None,
                expo_config=expo_cfg,
                native_sender=flaky,
                now=t0,
            )
            assert r1["retried"] == 1
            d4 = (
                await db.execute(
                    select(MobilePushDelivery).where(
                        MobilePushDelivery.notification_id == notif4.id,
                        MobilePushDelivery.token_id == token_id,
                    )
                )
            ).scalar_one()
            assert d4.status == "pending" and d4.attempts == 1
            assert d4.next_attempt_at == t0 + timedelta(seconds=30)
            r_early = await push_module.process_pending_push(
                db,
                config=None,
                expo_config=expo_cfg,
                native_sender=flaky,
                now=t0 + timedelta(seconds=5),
            )
            assert r_early["processed"] == 0
            r2 = await push_module.process_pending_push(
                db,
                config=None,
                expo_config=expo_cfg,
                native_sender=flaky,
                now=t0 + timedelta(seconds=31),
            )
            assert r2["sent"] == 1
            await db.refresh(d4)
            assert d4.status == "sent" and d4.attempts == 2

    _with_db(run)
