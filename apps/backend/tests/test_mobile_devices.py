"""移动端设备域：配对码、设备令牌、撤销与鉴权边界。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.config import postgre_addr, settings
from src.mobile import service as mobile_service
from src.mobile.auth import get_mobile_context
from src.mobile.service import (
    MobileDeviceService,
    clean_device_name,
    format_pairing_code,
    normalize_pairing_code,
    pairing_url,
)
from src.models import Base, MobileDevice, MobilePushSubscription, PluginAudit, Role, User
from src.user.auth.service import get_current_user


class FakeRedis:
    def __init__(self):
        self.data: dict[str, str] = {}
        self.ttl: dict[str, int] = {}
        self.fail_on_set = False
        self.fail_on_getdel = False

    def set(self, key, value, ex=None):
        if self.fail_on_set:
            raise ConnectionError("redis down")
        self.data[key] = value
        if ex is not None:
            self.ttl[key] = int(ex)
        return True

    def get(self, key):
        return self.data.get(key)

    def getdel(self, key):
        if self.fail_on_getdel:
            raise ConnectionError("redis down")
        return self.data.pop(key, None)

    def delete(self, key):
        self.data.pop(key, None)
        return 1

    def incr(self, key):
        value = int(self.data.get(key) or 0) + 1
        self.data[key] = str(value)
        return value

    def expire(self, key, seconds):
        self.ttl[key] = int(seconds)
        return True


def _with_db(callback):
    schema = f"test_mobile_{uuid.uuid4().hex[:8]}"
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


async def _seed(factory, *, active: bool = True):
    async with factory() as db:
        db.add(Role(id=1, name="user"))
        await db.flush()
        user = User(
            name=f"mobile-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=active,
            token_version=0,
        )
        other = User(
            name=f"other-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
        )
        db.add_all([user, other])
        await db.commit()
        await db.refresh(user)
        await db.refresh(other)
        return user, other


async def _auth(factory, token: str):
    async with factory() as db:
        return await get_mobile_context(token=token, db=db)


def test_pairing_code_helpers(monkeypatch):
    assert normalize_pairing_code("abcde fghjk") == "ABCDEFGHJK"
    assert format_pairing_code("ABCDEFGHJK") == "ABCDE-FGHJK"
    with pytest.raises(ValueError):
        normalize_pairing_code("ABCDE-FGHJ0")
    with pytest.raises(ValueError):
        normalize_pairing_code("short")

    assert clean_device_name("  My   Phone  ") == "My Phone"
    assert clean_device_name("") == "移动设备"
    assert len(clean_device_name("x" * 120)) == 80

    monkeypatch.setattr(settings, "mobile_public_url", "")
    assert pairing_url("ABCDEFGHJK") is None
    assert mobile_service.qr_svg_for("") is None
    monkeypatch.setattr(settings, "mobile_public_url", "https://ametrine.tailnet.ts.net/")
    assert (
        pairing_url("ABCDEFGHJK")
        == "https://ametrine.tailnet.ts.net/m/pair?code=ABCDE-FGHJK"
    )
    monkeypatch.setattr(settings, "mobile_public_url", "http://localhost:8000")
    assert pairing_url("ABCDEFGHJK") == "http://localhost:8000/m/pair?code=ABCDE-FGHJK"
    for bad in (
        "http://example.com",
        "javascript:alert(1)",
        "https://user:pw@example.com",
        "https://example.com/?x=1",
        "https://example.com/#frag",
    ):
        monkeypatch.setattr(settings, "mobile_public_url", bad)
        assert pairing_url("ABCDEFGHJK") is None, bad


def test_pairing_flow_token_hash_audit_and_single_use(monkeypatch):
    monkeypatch.setattr(settings, "mobile_public_url", "https://ametrine.example.ts.net")

    async def run(factory):
        user, _other = await _seed(factory)
        redis = FakeRedis()
        async with factory() as db:
            user = await db.get(User, user.id)
            svc = MobileDeviceService(db, redis)
            created = await svc.create_pairing_code(user)
            assert re.fullmatch(r"[A-Z2-9]{5}-[A-Z2-9]{5}", created["code"])
            assert created["expires_in"] == 600
            assert created["expires_at"]
            assert (
                created["pair_url"]
                == f"https://ametrine.example.ts.net/m/pair?code={created['code']}"
            )
            assert created["qr_svg"] and created["qr_svg"].lstrip().startswith("<svg")
            assert 'viewBox="0 0 ' in created["qr_svg"]
            assert " width=" not in created["qr_svg"][:160]
            assert len(redis.data) == 1
            redis_key, raw_value = next(iter(redis.data.items()))
            assert created["code"].replace("-", "") not in redis_key
            assert created["code"] not in raw_value
            assert redis.ttl[redis_key] == 600
            assert json.loads(raw_value) == {"user_id": user.id, "tv": 0}

            pair = await svc.pair_device(created["code"], "  iPhone  15 ", "10.0.0.1")
            token = pair["token"]
            assert token.startswith("amtm_") and len(token) > 60
            assert "token" not in pair["device"]
            assert pair["device"]["name"] == "iPhone 15"
            rows = (
                await db.execute(
                    MobileDevice.__table__.select().where(
                        MobileDevice.id == uuid.UUID(pair["device"]["id"])
                    )
                )
            ).all()
            assert len(rows) == 1
            row = rows[0]
            assert row.token_hash == hashlib.sha256(token.encode()).hexdigest()
            assert token not in json.dumps([str(v) for v in row])
            assert redis_key not in redis.data

            with pytest.raises(HTTPException) as again:
                await svc.pair_device(created["code"], "second", "10.0.0.1")
            assert again.value.status_code == 400
            assert again.value.detail == mobile_service.PAIR_INVALID_DETAIL

            audits = (
                await db.execute(
                    PluginAudit.__table__.select().where(PluginAudit.profile == "mobile")
                )
            ).all()
            actions = [a.action for a in audits]
            assert "pairing_code" in actions and "pair" in actions
            assert "pair_failed" in actions

            again_code = (await svc.create_pairing_code(user))["code"]
            user.token_version = 1
            await db.commit()
            with pytest.raises(HTTPException) as tv:
                await svc.pair_device(again_code, "old tv", "10.0.0.2")
            assert tv.value.status_code == 400

            code3 = (await svc.create_pairing_code(user))["code"]
            user.is_active = False
            await db.commit()
            with pytest.raises(HTTPException) as inactive:
                await svc.pair_device(code3, "disabled", "10.0.0.3")
            assert inactive.value.status_code == 400

    _with_db(run)


def test_pairing_invalid_format_rate_limit_and_redis_failure():
    async def run(factory):
        user, _ = await _seed(factory)
        redis = FakeRedis()
        async with factory() as db:
            user = await db.get(User, user.id)
            svc = MobileDeviceService(db, redis)
            with pytest.raises(HTTPException) as bad:
                await svc.pair_device("nope", "x", "10.1.1.1")
            assert bad.value.status_code == 400
            assert bad.value.detail == mobile_service.PAIR_INVALID_DETAIL
            assert redis.ttl[next(k for k in redis.data if "fail" in k)] == 900

            for _ in range(9):
                with pytest.raises(HTTPException):
                    await svc.pair_device("BAD", "x", "10.1.1.1")
            with pytest.raises(HTTPException) as limited:
                await svc.pair_device("BAD", "x", "10.1.1.1")
            assert limited.value.status_code == 429

            ok_code = (await svc.create_pairing_code(user))["code"]
            redis.fail_on_getdel = True
            with pytest.raises(HTTPException) as down:
                await svc.pair_device(ok_code, "x", "10.1.1.2")
            assert down.value.status_code == 503
            redis.fail_on_getdel = False

            redis.fail_on_set = True
            with pytest.raises(HTTPException) as set_down:
                await svc.create_pairing_code(user)
            assert set_down.value.status_code == 503

    _with_db(run)


def test_device_list_revoke_auth_lifecycle_and_scope_isolation():
    async def run(factory):
        user, other = await _seed(factory)
        redis = FakeRedis()
        async with factory() as db:
            user = await db.get(User, user.id)
            other = await db.get(User, other.id)
            svc = MobileDeviceService(db, redis)
            code1 = (await svc.create_pairing_code(user))["code"]
            code2 = (await svc.create_pairing_code(other))["code"]
            pair1 = await svc.pair_device(code1, "Phone A", "10.2.2.1")
            pair2 = await svc.pair_device(code2, "Phone B", "10.2.2.2")
            token1 = pair1["token"]
            token2 = pair2["token"]
            device1_id = pair1["device"]["id"]
            device2_id = pair2["device"]["id"]

            devices = await svc.list_devices(user)
            assert [d["name"] for d in devices] == ["Phone A"]
            serialized_devices = json.dumps(devices)
            assert "token_hash" not in serialized_devices
            assert token1 not in serialized_devices and token2 not in serialized_devices

        ctx = await _auth(factory, token1)
        assert ctx.user.id == user.id and str(ctx.device.id) == device1_id
        first_seen = ctx.device.last_seen_at
        assert first_seen is not None

        # 5 分钟内不重复写 last_seen_at
        async with factory() as db2:
            row = await db2.get(MobileDevice, uuid.UUID(device1_id))
            old = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(seconds=60)
            row.last_seen_at = old
            await db2.commit()
        ctx = await _auth(factory, token1)
        assert ctx.device.last_seen_at == old

        async with factory() as db2:
            row = await db2.get(MobileDevice, uuid.UUID(device1_id))
            row.last_seen_at = datetime.now(timezone.utc) - timedelta(hours=2)
            await db2.commit()
        ctx = await _auth(factory, token1)
        assert ctx.device.last_seen_at > datetime.now(timezone.utc) - timedelta(seconds=10)

        for bad in ("", "amtm_nope", "amtm_" + "x" * 60, "eyJhbGciOiJIUzI1NiJ9.e30.x"):
            with pytest.raises(HTTPException) as exc:
                await _auth(factory, bad)
            assert exc.value.status_code == 401

        other_ctx = await _auth(factory, token2)
        assert other_ctx.user.id == other.id

        with pytest.raises(HTTPException) as jwt_reject:
            await get_current_user(token=token1, user_service=SimpleNamespace())
        assert jwt_reject.value.status_code == 401

        async with factory() as db:
            svc = MobileDeviceService(db)
            other_row = await db.get(User, other.id)
            with pytest.raises(HTTPException) as foreign:
                await svc.revoke_device(other_row, device1_id)
            assert foreign.value.status_code == 404
            user_row = await db.get(User, user.id)
            await svc.revoke_device(user_row, device1_id)
            with pytest.raises(HTTPException) as repeat:
                await svc.revoke_device(user_row, device1_id)
            assert repeat.value.status_code == 404
            assert (await svc.list_devices(user_row)) == []

        with pytest.raises(HTTPException) as dead:
            await _auth(factory, token1)
        assert dead.value.status_code == 401

        # token_version 变化与停用账号立即失效
        state = await _auth(factory, token2)
        assert state.user.id == other.id
        async with factory() as db:
            other_user = await db.get(User, other.id)
            other_user.token_version = 2
            await db.commit()
        with pytest.raises(HTTPException) as tv:
            await _auth(factory, token2)
        assert tv.value.status_code == 401
        async with factory() as db:
            other_user = await db.get(User, other.id)
            other_user.token_version = 0
            other_user.is_active = False
            await db.commit()
        with pytest.raises(HTTPException) as disabled:
            await _auth(factory, token2)
        assert disabled.value.status_code == 401

        async with factory() as db:
            audits = (
                await db.execute(
                    PluginAudit.__table__.select().where(
                        PluginAudit.profile == "mobile",
                        PluginAudit.action == "revoke",
                    )
                )
            ).all()
            assert len(audits) == 1 and audits[0].user_id == user.id
            other_user = await db.get(User, other.id)
            other_user.is_active = True
            await db.commit()

        ctx2 = await _auth(factory, token2)
        async with factory() as db:
            db.add(
                MobilePushSubscription(
                    device_id=uuid.UUID(device2_id),
                    endpoint="https://push.example/abc",
                    p256dh="p",
                    auth="a",
                    locale="zh-CN",
                )
            )
            await db.commit()
        async with factory() as db:
            other_user = await db.get(User, other.id)
            await MobileDeviceService(db).revoke_device(other_user, device2_id)
        async with factory() as db:
            left = (
                await db.execute(
                    MobilePushSubscription.__table__.select().where(
                        MobilePushSubscription.device_id == uuid.UUID(device2_id)
                    )
                )
            ).all()
            assert left == []

    _with_db(run)
