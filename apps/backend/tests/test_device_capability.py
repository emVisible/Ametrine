"""Step 4：统一设备身份、能力令牌账本、委托衰减与 runtime/移动端接入。"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.build import dsh as dsh_module
from src.build import gateway
from src.capability.controller import (
    CapabilityIssueIn,
    DeviceCreateIn,
    DeviceRotateIn,
    issue_capability,
    list_capabilities,
    list_devices,
    register_device,
    revoke_capability,
    revoke_device,
    rotate_device_key,
)
from src.capability.device import DeviceService
from src.capability.service import (
    PA_AGENT_SCOPE,
    RUNTIME_BASE_SCOPES,
    CapabilityService,
    decode_capability_token,
)
from src.config import postgre_addr
from src.mobile.auth import get_mobile_context, hash_mobile_token
from src.mobile.service import (
    MobileDeviceService,
    _pair_code_key,
    normalize_pairing_code,
)
from src.models import (
    Base,
    CapabilityGrant,
    Device,
    MobileDevice,
    MobilePushSubscription,
    MobilePushToken,
    PluginAudit,
    Role,
    Tenant,
    TenantMember,
    User,
)
from src.pa.controller import _agent_task

PEM_KEY = (
    "-----BEGIN PUBLIC KEY-----\n"
    "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEexampleexampleexample\n"
    "-----END PUBLIC KEY-----"
)
JWK_KEY = json.dumps(
    {
        "kty": "EC",
        "crv": "P-256",
        "x": "f83OJ3D2xF1Bg8vub9tLe1gHMzV76e8Tus9uPHvRVEU",
        "y": "x_FEzRu9m36HLN_tue659LNpXW6pCyStikYjKIWI5a0",
    }
)


class _SessionCtx:
    def __init__(self, factory):
        self._ctx = factory()

    async def __aenter__(self):
        return await self._ctx.__aenter__()

    async def __aexit__(self, *args):
        return await self._ctx.__aexit__(*args)


def _with_db(callback):
    schema = f"test_device_cap_{uuid.uuid4().hex[:8]}"
    base = make_url(postgre_addr)
    admin = create_async_engine(base)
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
        db.add_all([Role(id=1, name="user"), Role(id=3, name="admin")])
        await db.flush()
        t1 = Tenant(name=f"team-{uuid.uuid4().hex[:6]}", mode="knowledge")
        t2 = Tenant(name=f"other-{uuid.uuid4().hex[:6]}", mode="knowledge")
        db.add_all([t1, t2])
        await db.flush()
        owner = User(
            name=f"owner-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            tenant_id=t1.id,
            personal_tenant_id=t1.id,
        )
        mate = User(
            name=f"mate-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            tenant_id=t1.id,
            personal_tenant_id=t1.id,
        )
        outsider = User(
            name=f"out-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            tenant_id=t2.id,
            personal_tenant_id=t2.id,
        )
        db.add_all([owner, mate, outsider])
        await db.flush()
        db.add_all(
            [
                TenantMember(tenant_id=t1.id, user_id=owner.id, role="owner"),
                TenantMember(tenant_id=t1.id, user_id=mate.id, role="member"),
                TenantMember(tenant_id=t2.id, user_id=outsider.id, role="owner"),
            ]
        )
        await db.commit()
        for row in (owner, mate, outsider, t1, t2):
            await db.refresh(row)
        return SimpleNamespace(
            t1=t1, t2=t2, owner=owner, mate=mate, outsider=outsider
        )


def test_device_registry_rotation_revocation_and_cascades():
    async def run(factory):
        seed = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, seed.owner.id)
            mate = await db.get(User, seed.mate.id)
            devices = DeviceService(db)

            for kwargs in (
                {"name": " "},
                {"name": "x", "kind": "toaster"},
                {"name": "x", "trust_level": "root"},
                {"name": "x", "public_key": "not-json"},
                {"name": "x", "public_key": '{"crv": "P-256"}'},
                {"name": "x", "public_key": "-----BEGIN PUBLIC KEY-----only"},
                {"name": "x", "public_key": ""},
            ):
                with pytest.raises(HTTPException) as bad:
                    await devices.register(owner, **kwargs)
                assert bad.value.status_code == 422

            d1 = await devices.register(
                owner,
                name="Laptop",
                kind="desktop",
                public_key=PEM_KEY,
                trust_level="trusted",
            )
            d2 = await devices.register(
                owner,
                name="Phone Key",
                kind="mobile",
                public_key=JWK_KEY,
                trust_level="standard",
            )
            m_device = await devices.register(
                mate, name="Mate Laptop", kind="desktop"
            )
            assert d1.key_version == 0 and d1.public_key == PEM_KEY
            assert d2.key_version == 0 and d2.trust_level == "standard"

            listed = await devices.list_devices(owner)
            assert {item["id"] for item in listed} == {str(d1.id), str(d2.id)}
            assert "public_key" not in listed[0]
            assert [item["id"] for item in await devices.list_devices(mate)] == [
                str(m_device.id)
            ]
            with pytest.raises(HTTPException) as other_device:
                await devices.revoke(owner, str(m_device.id))
            assert other_device.value.status_code == 404
            with pytest.raises(HTTPException) as bad_id:
                await devices.revoke(mate, "not-a-uuid")
            assert bad_id.value.status_code == 404

            caps = CapabilityService(db)
            bound_1 = await caps.issue(
                user=owner,
                tenant_id=seed.t1.id,
                scopes=("build:gateway", "pa:agent"),
                audience="build.runtime",
                device_id=str(d1.id),
                session_id="s1",
                act=[{"type": "user", "id": str(owner.id)}],
            )
            bound_2 = await caps.issue(
                user=owner,
                tenant_id=seed.t1.id,
                scopes=("read",),
                audience="generic",
                device_id=str(d1.id),
            )
            free = await caps.issue(
                user=owner,
                tenant_id=seed.t1.id,
                scopes=("read",),
                audience="generic",
            )
            ctx = await caps.verify(
                bound_1.token,
                audience="build.runtime",
                required_scopes=("build:gateway",),
            )
            assert ctx.device_id == str(d1.id)
            assert ctx.act == ({"type": "user", "id": str(owner.id)},)
            with pytest.raises(HTTPException) as wrong_dev:
                await caps.verify(
                    bound_1.token,
                    audience="build.runtime",
                    required_device_id=str(d2.id),
                )
            assert wrong_dev.value.status_code == 403

            with pytest.raises(HTTPException) as same_key:
                await devices.rotate_key(owner, str(d1.id), PEM_KEY)
            assert same_key.value.status_code == 422
            with pytest.raises(HTTPException) as no_key:
                await devices.rotate_key(owner, str(d1.id), None)
            assert no_key.value.status_code == 422
            rotated = await devices.rotate_key(owner, str(d1.id), JWK_KEY)
            assert rotated.key_version == 1 and rotated.public_key == JWK_KEY

            # 旧密钥签发的令牌全部失效；未绑定设备的令牌不受影响
            for token in (bound_1.token, bound_2.token):
                with pytest.raises(HTTPException) as revoked:
                    await caps.verify(token, audience="generic", required_scopes=("read",))
                assert revoked.value.status_code == 401
            await caps.verify(free.token, audience="generic", required_scopes=("read",))

            bound_3 = await caps.issue(
                user=owner,
                tenant_id=seed.t1.id,
                scopes=("read",),
                audience="generic",
                device_id=str(d1.id),
            )
            await caps.verify(
                bound_3.token,
                audience="generic",
                required_device_id=str(d1.id),
            )
            revoked_res = await devices.revoke(owner, str(d1.id))
            assert revoked_res["ok"] is True
            with pytest.raises(HTTPException) as gone_token:
                await caps.verify(bound_3.token, audience="generic", required_scopes=("read",))
            assert gone_token.value.status_code == 401
            with pytest.raises(HTTPException) as twice:
                await devices.revoke(owner, str(d1.id))
            assert twice.value.status_code == 409
            with pytest.raises(HTTPException) as rotate_gone:
                await devices.rotate_key(owner, str(d1.id), PEM_KEY)
            assert rotate_gone.value.status_code == 409

            active = await devices.list_devices(owner)
            assert [item["id"] for item in active] == [str(d2.id)]
            all_rows = await devices.list_devices(owner, include_revoked=True)
            by_id = {item["id"]: item for item in all_rows}
            assert by_id[str(d1.id)]["status"] == "revoked"
            assert by_id[str(d1.id)]["revoked_at"] is not None

            # 吊销统一设备：移动配对、推送订阅/token 与绑定能力令牌一起失效
            d3 = await devices.register(owner, name="Phone", kind="mobile")
            mobile = MobileDevice(
                user_id=owner.id,
                device_id=d3.id,
                name="Phone",
                token_hash=hash_mobile_token("amtm_" + uuid.uuid4().hex),
                token_version=int(owner.token_version or 0),
            )
            db.add(mobile)
            await db.flush()
            db.add(
                MobilePushSubscription(
                    device_id=mobile.id,
                    endpoint="https://push.example/sub",
                    p256dh="p256dh-key",
                    auth="auth-secret",
                )
            )
            db.add(
                MobilePushToken(
                    device_id=mobile.id,
                    provider="expo",
                    token="ExponentPushToken[abc]",
                )
            )
            await db.commit()
            bound_mobile = await caps.issue(
                user=owner,
                tenant_id=seed.t1.id,
                scopes=("read",),
                audience="mobile",
                device_id=str(d3.id),
            )
            await caps.verify(bound_mobile.token, audience="mobile", required_scopes=("read",))
            await devices.revoke(owner, str(d3.id))
            await db.refresh(mobile)
            assert mobile.revoked_at is not None
            assert (
                await db.execute(
                    select(MobilePushSubscription.id).where(
                        MobilePushSubscription.device_id == mobile.id
                    )
                )
            ).scalar_one_or_none() is None
            assert (
                await db.execute(
                    select(MobilePushToken.id).where(
                        MobilePushToken.device_id == mobile.id
                    )
                )
            ).scalar_one_or_none() is None
            with pytest.raises(HTTPException):
                await caps.verify(bound_mobile.token, audience="mobile")

    _with_db(run)


def test_capability_issue_verify_delegation_and_invalidation():
    async def run(factory):
        seed = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, seed.owner.id)
            mate = await db.get(User, seed.mate.id)
            svc = CapabilityService(db)

            with pytest.raises(HTTPException) as cross_tenant:
                await svc.issue(
                    user=owner,
                    tenant_id=seed.t2.id,
                    scopes=("read",),
                    audience="generic",
                )
            assert cross_tenant.value.status_code == 403
            for bad_kwargs, status_code in (
                ({"scopes": []}, 422),
                ({"scopes": ("has space",)}, 422),
                ({"ttl_seconds": 0}, 422),
                ({"audience": ""}, 422),
                ({"device_id": str(uuid.uuid4())}, 404),
                ({"device_id": "not-uuid"}, 404),
            ):
                kwargs = {
                    "user": owner,
                    "tenant_id": seed.t1.id,
                    "scopes": ("read",),
                    "audience": "generic",
                    **bad_kwargs,
                }
                with pytest.raises(HTTPException) as invalid:
                    await svc.issue(**kwargs)
                assert invalid.value.status_code == status_code, bad_kwargs

            wid = str(uuid.uuid4())
            parent = await svc.issue(
                user=owner,
                tenant_id=seed.t1.id,
                scopes=("read", "write", "build:*"),
                audience="parent-aud",
                ttl_seconds=120,
                workspace_id=wid,
                session_id="sess-parent",
                act=[{"type": "user", "id": str(owner.id)}],
                meta={"purpose": "delegation"},
            )
            assert parent.token.startswith("cap_")
            payload = decode_capability_token(parent.token)
            assert payload["typ"] == "capability" and payload["jti"] == parent.jti
            assert payload["tid"] == seed.t1.id and payload["utv"] == 0
            assert payload["wid"] == wid and payload["sid"] == "sess-parent"
            assert payload["aud"] == "parent-aud"
            assert payload["scope"] == ["read", "write", "build:*"]
            assert payload["act"] == [{"type": "user", "id": str(owner.id)}]
            assert payload["acl_epoch"] == 0

            ctx = await svc.verify(
                parent.token,
                audience="parent-aud",
                required_scopes=("build:git",),
                required_session_id="sess-parent",
            )
            assert ctx.user_id == owner.id and ctx.tenant_id == seed.t1.id
            assert ctx.workspace_id == wid and ctx.session_id == "sess-parent"
            assert ctx.scopes == ("read", "write", "build:*")
            for kwargs, status_code in (
                ({"audience": "other-aud", "required_scopes": ()}, 403),
                ({"audience": "parent-aud", "required_scopes": ("admin",)}, 403),
                (
                    {
                        "audience": "parent-aud",
                        "required_scopes": (),
                        "required_session_id": "other-session",
                    },
                    403,
                ),
                (
                    {
                        "audience": "parent-aud",
                        "required_scopes": (),
                        "required_device_id": str(uuid.uuid4()),
                    },
                    403,
                ),
            ):
                with pytest.raises(HTTPException) as denied:
                    await svc.verify(parent.token, **kwargs)
                assert denied.value.status_code == status_code, kwargs

            child = await svc.issue(
                user=owner,
                tenant_id=seed.t1.id,
                scopes=("read", "build:git"),
                audience="child-aud",
                ttl_seconds=3600,
                parent_jti=parent.jti,
                act=[{"type": "agent", "id": "agent-1"}],
            )
            assert child.context.expires_at <= parent.context.expires_at
            assert child.context.act == (
                {"type": "user", "id": str(owner.id)},
                {"type": "agent", "id": "agent-1"},
            )
            assert child.context.parent_jti == parent.jti
            child_payload = decode_capability_token(child.token)
            assert child_payload["pjti"] == parent.jti
            assert child_payload["aud"] == "child-aud"
            assert child_payload["scope"] == ["read", "build:git"]
            child_ctx = await svc.verify(
                child.token, audience="child-aud", required_scopes=("build:git",)
            )
            assert child_ctx.parent_jti == parent.jti
            assert child_ctx.act == (
                {"type": "user", "id": str(owner.id)},
                {"type": "agent", "id": "agent-1"},
            )
            with pytest.raises(HTTPException) as escalation:
                await svc.issue(
                    user=owner,
                    tenant_id=seed.t1.id,
                    scopes=("build:git", "admin:*"),
                    audience="child-aud",
                    parent_jti=parent.jti,
                )
            assert escalation.value.status_code == 403

            # 非所有者不能撤销
            with pytest.raises(HTTPException) as wrong_owner:
                await svc.revoke_jti(parent.jti, owner_user_id=mate.id)
            assert wrong_owner.value.status_code == 404
            assert await svc.revoke_jti(parent.jti, owner_user_id=owner.id) is True
            with pytest.raises(HTTPException) as parent_revoked:
                await svc.verify(parent.token, audience="parent-aud")
            assert parent_revoked.value.status_code == 401
            with pytest.raises(HTTPException) as child_revoked:
                await svc.verify(child.token, audience="child-aud")
            assert child_revoked.value.status_code == 401
            assert await svc.revoke_jti(parent.jti, owner_user_id=owner.id) is False

            # 账本过期
            expiring = await svc.issue(
                user=owner,
                tenant_id=seed.t1.id,
                scopes=("read",),
                audience="generic",
                ttl_seconds=600,
            )
            row = await db.get(CapabilityGrant, expiring.jti)
            row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            await db.commit()
            with pytest.raises(HTTPException) as expired:
                await svc.verify(expiring.token, audience="generic")
            assert expired.value.status_code == 401

            # 租户 ACL epoch 变更后旧令牌失效，新令牌携带新 epoch
            epoch_token = await svc.issue(
                user=owner,
                tenant_id=seed.t1.id,
                scopes=("read",),
                audience="generic",
            )
            await db.execute(
                update(Tenant)
                .where(Tenant.id == seed.t1.id)
                .values(acl_epoch=Tenant.acl_epoch + 1)
            )
            await db.commit()
            with pytest.raises(HTTPException) as epoch_changed:
                await svc.verify(epoch_token.token, audience="generic")
            assert epoch_changed.value.status_code == 401
            fresh_epoch = await svc.issue(
                user=owner,
                tenant_id=seed.t1.id,
                scopes=("read",),
                audience="generic",
            )
            assert fresh_epoch.context.acl_epoch == 1
            await svc.verify(fresh_epoch.token, audience="generic")

            # 账号 token_version 变更后旧令牌失效
            version_token = await svc.issue(
                user=owner,
                tenant_id=seed.t1.id,
                scopes=("read",),
                audience="generic",
            )
            await db.execute(
                update(User)
                .where(User.id == owner.id)
                .values(token_version=User.token_version + 1)
            )
            await db.commit()
            await db.refresh(owner)
            with pytest.raises(HTTPException) as version_changed:
                await svc.verify(version_token.token, audience="generic")
            assert version_changed.value.status_code == 401
            fresh_version = await svc.issue(
                user=owner,
                tenant_id=seed.t1.id,
                scopes=("read",),
                audience="generic",
            )
            assert fresh_version.context.user.token_version == 1
            await svc.verify(fresh_version.token, audience="generic")

            # 成员资格移除后旧令牌与重新签发都被拒绝
            mate_token = await svc.issue(
                user=mate,
                tenant_id=seed.t1.id,
                scopes=("read",),
                audience="generic",
            )
            await svc.verify(mate_token.token, audience="generic")
            # 保留另一个租户的成员行，确保不再命中「无任何成员行」的遗留兼容
            db.add(
                TenantMember(tenant_id=seed.t2.id, user_id=mate.id, role="member")
            )
            await db.commit()
            await db.execute(
                delete(TenantMember).where(
                    TenantMember.user_id == mate.id,
                    TenantMember.tenant_id == seed.t1.id,
                )
            )
            await db.commit()
            with pytest.raises(HTTPException) as member_gone:
                await svc.verify(mate_token.token, audience="generic")
            assert member_gone.value.status_code == 401
            with pytest.raises(HTTPException) as reissue_denied:
                await svc.issue(
                    user=mate,
                    tenant_id=seed.t1.id,
                    scopes=("read",),
                    audience="generic",
                )
            assert reissue_denied.value.status_code == 403

            # 声明与账本不一致时拒绝（防伪造范围/受众/act）
            tamper = await svc.issue(
                user=owner,
                tenant_id=seed.t1.id,
                scopes=("read",),
                audience="generic",
            )
            ledger_row = await db.get(CapabilityGrant, tamper.jti)
            original_scopes = list(ledger_row.scopes)
            ledger_row.scopes = ["read", "admin"]
            await db.commit()
            with pytest.raises(HTTPException) as tampered:
                await svc.verify(tamper.token, audience="generic")
            assert tampered.value.status_code == 401
            await db.execute(
                update(CapabilityGrant)
                .where(CapabilityGrant.jti == tamper.jti)
                .values(scopes=original_scopes)
            )
            await db.commit()
            await svc.verify(tamper.token, audience="generic")

    _with_db(run)


class _FakeRedis:
    def __init__(self):
        self.data: dict[str, str] = {}

    def get(self, key):
        return self.data.get(key)

    def getdel(self, key):
        return self.data.pop(key, None)

    def incr(self, key):
        value = int(self.data.get(key, "0")) + 1
        self.data[key] = str(value)
        return value

    def expire(self, key, seconds):
        return True

    def delete(self, key):
        self.data.pop(key, None)


def test_mobile_pairing_uses_canonical_device_and_revocation_auth():
    async def run(factory):
        seed = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, seed.owner.id)
            redis = _FakeRedis()
            service = MobileDeviceService(db, redis)
            code = "ABCDE23456"
            normalized = normalize_pairing_code(code)
            pair_payload = json.dumps(
                {"user_id": owner.id, "tv": int(owner.token_version or 0)}
            )

            redis.data[_pair_code_key(normalized)] = pair_payload
            paired = await service.pair_device(code, "My Phone", "127.0.0.1")
            token = paired["token"]
            assert token.startswith("amtm_")
            mobile = await db.get(MobileDevice, uuid.UUID(paired["device"]["id"]))
            assert mobile.device_id is not None
            canonical = await db.get(Device, mobile.device_id)
            assert canonical is not None
            assert canonical.user_id == owner.id and canonical.kind == "mobile"
            assert canonical.status == "active" and canonical.name == "My Phone"

            mobile_ctx = await get_mobile_context(token=token, db=db)
            assert mobile_ctx.user.id == owner.id and mobile_ctx.device.id == mobile.id
            listed = await DeviceService(db).list_devices(owner)
            assert any(
                item["id"] == str(canonical.id) and item["kind"] == "mobile"
                for item in listed
            )

            caps = CapabilityService(db)
            bound = await caps.issue(
                user=owner,
                tenant_id=seed.t1.id,
                scopes=("read",),
                audience="mobile",
                device_id=str(canonical.id),
            )
            await caps.verify(bound.token, audience="mobile", required_scopes=("read",))
            # 撤销移动配对 → 统一设备与绑定能力令牌一起失效
            result = await service.revoke_device(owner, str(mobile.id))
            assert result["ok"] is True
            await db.refresh(mobile)
            await db.refresh(canonical)
            assert mobile.revoked_at is not None
            assert canonical.status == "revoked" and canonical.revoked_at is not None
            with pytest.raises(HTTPException) as cap_gone:
                await caps.verify(bound.token, audience="mobile")
            assert cap_gone.value.status_code == 401
            with pytest.raises(HTTPException) as auth_gone:
                await get_mobile_context(token=token, db=db)
            assert auth_gone.value.status_code == 401

            # 反向：吊销统一设备会联动移动配对与移动鉴权
            redis.data[_pair_code_key(normalized)] = pair_payload
            paired2 = await service.pair_device(code, "Phone 2", "127.0.0.1")
            mobile2 = await db.get(MobileDevice, uuid.UUID(paired2["device"]["id"]))
            canonical2 = await db.get(Device, mobile2.device_id)
            assert (await get_mobile_context(token=paired2["token"], db=db)).user.id == owner.id
            await DeviceService(db).revoke(owner, str(canonical2.id))
            await db.refresh(mobile2)
            assert mobile2.revoked_at is not None
            with pytest.raises(HTTPException) as auth_gone_2:
                await get_mobile_context(token=paired2["token"], db=db)
            assert auth_gone_2.value.status_code == 401

            # 即使移动配对行未撤销，统一设备被单独吊销时移动鉴权也拒绝
            redis.data[_pair_code_key(normalized)] = pair_payload
            paired3 = await service.pair_device(code, "Phone 3", "127.0.0.1")
            mobile3 = await db.get(MobileDevice, uuid.UUID(paired3["device"]["id"]))
            canonical3 = await db.get(Device, mobile3.device_id)
            canonical3.status = "revoked"
            canonical3.revoked_at = datetime.now(timezone.utc)
            await db.commit()
            with pytest.raises(HTTPException) as canonical_gone:
                await get_mobile_context(token=paired3["token"], db=db)
            assert canonical_gone.value.status_code == 401
            assert "设备已撤销" in str(canonical_gone.value.detail)

    _with_db(run)


def test_device_capability_http_api_paths():
    async def run(factory):
        seed = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, seed.owner.id)
            mate = await db.get(User, seed.mate.id)
            device = await register_device(
                DeviceCreateIn(name="API Laptop", kind="desktop", public_key=PEM_KEY),
                current_user=owner,
                db=db,
            )
            assert device["has_public_key"] is True and device["key_version"] == 0
            rotated = await rotate_device_key(
                device["id"],
                DeviceRotateIn(public_key=JWK_KEY),
                current_user=owner,
                db=db,
            )
            assert rotated["key_version"] == 1
            listed = await list_devices(False, current_user=owner, db=db)
            assert [item["id"] for item in listed] == [device["id"]]

            wid = str(uuid.uuid4())
            issued = await issue_capability(
                CapabilityIssueIn(
                    device_id=device["id"],
                    workspace_id=wid,
                    audience="build.runtime",
                    scopes=["build:gateway", "build:stream"],
                    ttl_seconds=600,
                ),
                current_user=owner,
                db=db,
            )
            assert issued["token"].startswith("cap_")
            assert issued["tenant_id"] == seed.t1.id
            assert issued["device_id"] == device["id"]
            assert issued["workspace_id"] == wid
            assert issued["scopes"] == ["build:gateway", "build:stream"]
            assert issued["audience"] == "build.runtime"
            grants = await list_capabilities(False, current_user=owner, db=db)
            assert any(item["jti"] == issued["jti"] for item in grants)

            with pytest.raises(HTTPException) as cross_tenant:
                await issue_capability(
                    CapabilityIssueIn(tenant_id=seed.t2.id, audience="generic"),
                    current_user=owner,
                    db=db,
                )
            assert cross_tenant.value.status_code == 403
            with pytest.raises(HTTPException) as bad_workspace:
                await issue_capability(
                    CapabilityIssueIn(workspace_id="not-a-uuid"),
                    current_user=owner,
                    db=db,
                )
            assert bad_workspace.value.status_code == 422

            with pytest.raises(HTTPException) as other_revoke:
                await revoke_capability(
                    issued["jti"], current_user=mate, db=db
                )
            assert other_revoke.value.status_code == 404
            revoked = await revoke_capability(
                issued["jti"], current_user=owner, db=db
            )
            assert revoked["revoked"] is True
            again = await revoke_capability(
                issued["jti"], current_user=owner, db=db
            )
            assert again["revoked"] is False

            gone = await revoke_device(
                device["id"], current_user=owner, db=db
            )
            assert gone["ok"] is True
            with pytest.raises(HTTPException) as not_owned:
                await rotate_device_key(
                    device["id"],
                    DeviceRotateIn(public_key=PEM_KEY),
                    current_user=mate,
                    db=db,
                )
            assert not_owned.value.status_code == 404

            # 审计落在统一 profile 下
            audits = (
                await db.execute(
                    select(PluginAudit)
                    .where(PluginAudit.profile.in_(["device", "capability"]))
                    .order_by(PluginAudit.id.asc())
                )
            ).scalars().all()
            assert {"register", "rotate_key", "revoke"} <= {
                row.action for row in audits if row.profile == "device"
            }
            assert {"issue", "revoke"} <= {
                row.action for row in audits if row.profile == "capability"
            }

    _with_db(run)


def test_gateway_and_pa_runtime_capability_enforcement(monkeypatch):
    async def run(factory):
        seed = await _seed(factory)
        monkeypatch.setattr(
            dsh_module, "async_session", lambda: _SessionCtx(factory)
        )
        monkeypatch.setattr(
            gateway, "async_session", lambda: _SessionCtx(factory)
        )
        monkeypatch.setattr(gateway.bindings, "current_spec", lambda role: None)

        async with factory() as db:
            owner = await db.get(User, seed.owner.id)
            sid = str(uuid.uuid4())
            wid = str(uuid.uuid4())
            grant = await gateway.issue_runtime_grant(
                db,
                owner,
                session_id=sid,
                workspace_id=wid,
                extra_scopes=(PA_AGENT_SCOPE,),
            )
            payload = decode_capability_token(grant.token)
            assert payload["act"] == [{"type": "runtime", "id": sid}]
            assert payload["aud"] == "build.runtime"
            assert payload["wid"] == wid and payload["sid"] == sid
            assert set(payload["scope"]) == set(RUNTIME_BASE_SCOPES) | {PA_AGENT_SCOPE}
            assert payload["acl_epoch"] == 0 and payload["utv"] == 0
            ledger = await db.get(CapabilityGrant, grant.jti)
            assert ledger is not None and ledger.session_id == sid

            authorized = await gateway.authorize_grant(
                grant.token,
                audience="build.runtime",
                required_scopes=("build:gateway",),
                db=db,
            )
            assert authorized is not None and authorized.user_id == owner.id
            assert await gateway.authorize_grant(
                grant.token,
                audience="build.runtime",
                required_scopes=("admin:all",),
                db=db,
            ) is None
            assert await gateway.authorize_grant(
                grant.token,
                audience="wrong.audience",
                required_scopes=("build:gateway",),
                db=db,
            ) is None

            def _req(token: str):
                return SimpleNamespace(
                    headers={"authorization": f"Bearer {token}"}
                )

            # gateway /models 真实路由：合法 runtime token 通过；缺 scope/受众错/撤销/过期拒绝
            models_res = await gateway.models(_req(grant.token))
            assert models_res["object"] == "list"
            assert models_res["data"][0]["id"] == "ametrine-build"

            svc = CapabilityService(db)
            weak = await svc.issue(
                user=owner,
                tenant_id=seed.t1.id,
                scopes=("read",),
                audience="build.runtime",
                session_id=sid,
            )
            assert (await gateway.models(_req(weak.token))).status_code == 401
            wrong_aud = await svc.issue(
                user=owner,
                tenant_id=seed.t1.id,
                scopes=("build:gateway",),
                audience="other.audience",
                session_id=sid,
            )
            assert (await gateway.models(_req(wrong_aud.token))).status_code == 401
            revoked = await svc.issue(
                user=owner,
                tenant_id=seed.t1.id,
                scopes=("build:gateway",),
                audience="build.runtime",
                session_id=sid,
            )
            await svc.revoke_jti(revoked.jti, owner_user_id=owner.id)
            assert (await gateway.models(_req(revoked.token))).status_code == 401
            expired = await svc.issue(
                user=owner,
                tenant_id=seed.t1.id,
                scopes=("build:gateway",),
                audience="build.runtime",
                session_id=sid,
            )
            row = await db.get(CapabilityGrant, expired.jti)
            row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            await db.commit()
            assert (await gateway.models(_req(expired.token))).status_code == 401

            # PA agent 端点要求 pa:agent scope
            no_pa = await gateway.issue_runtime_grant(
                db, owner, session_id=sid, workspace_id=wid
            )
            with pytest.raises(HTTPException) as pa_denied:
                await _agent_task(_req(no_pa.token), db)
            assert pa_denied.value.status_code == 401
            # 带 pa:agent 的 runtime token 通过鉴权，随后因会话不是任务而 404
            with pytest.raises(HTTPException) as not_task:
                await _agent_task(_req(grant.token), db)
            assert not_task.value.status_code == 404

            # runtime 结束：内存 grant 摘除 + 账本吊销
            assert gateway.grant_for(grant.token) is not None
            await dsh_module._revoke_runtime_grant(grant)
            assert gateway.grant_for(grant.token) is None
            db.expire_all()
            assert await gateway.authorize_grant(
                grant.token,
                audience="build.runtime",
                required_scopes=("build:gateway",),
                db=db,
            ) is None

    _with_db(run)


def test_device_capability_routes_registered_and_require_auth():
    from fastapi.testclient import TestClient
    from main import app

    paths = app.openapi()["paths"]
    assert "get" in paths["/api/devices"] and "post" in paths["/api/devices"]
    assert "delete" in paths["/api/devices/{device_id}"]
    assert "post" in paths["/api/devices/{device_id}/keys"]
    assert "get" in paths["/api/capabilities"] and "post" in paths["/api/capabilities"]
    assert "delete" in paths["/api/capabilities/{jti}"]

    client = TestClient(app)
    assert client.get("/api/devices").status_code == 401
    assert client.delete(f"/api/devices/{uuid.uuid4()}").status_code == 401
    assert client.post(
        f"/api/devices/{uuid.uuid4()}/keys", json={"public_key": JWK_KEY}
    ).status_code == 401
    assert client.post(
        "/api/capabilities",
        json={"audience": "generic", "scopes": ["read"]},
    ).status_code == 401
    assert client.get("/api/capabilities").status_code == 401
    assert client.delete(f"/api/capabilities/{uuid.uuid4()}").status_code == 401
    # capability 前缀令牌不能冒充用户 JWT 访问普通 API
    assert client.get(
        "/api/devices", headers={"Authorization": "Bearer cap_not-a-jwt"}
    ).status_code == 401
