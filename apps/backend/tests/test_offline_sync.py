"""Step 5：签名离线授权包、离线 op-log/冲突隔离、租户密钥与加密备份。"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from jose import jwt
from sqlalchemy import delete, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from main import app
from src.capability.device import DeviceService
from src.client import get_relation_db
from src.config import algorithm, postgre_addr, secret_key
from src.models import (
    Base,
    Device,
    MobileDevice,
    OfflineAuthzPack,
    OfflineDocument,
    OfflineOperation,
    PersonalHouse,
    PluginAudit,
    Role,
    Tenant,
    TenantMember,
    User,
)
from src.mobile.auth import hash_mobile_token
from src.mobile.service import MobileDeviceService
from src.offline import backup as backup_module
from src.offline.authz import (
    MAX_OFFLINE_TTL_SECONDS,
    OfflineAuthzService,
    decode_pack_token,
)
from src.offline.backup import BackupService, TenantKeyService
from src.offline.dto import OfflineOpIn, OfflineSyncIn
from src.offline.sync import OfflineSyncService
from src.personal.dto import PersonalLedgerIn
from src.personal.service import PersonalService

PEM_KEY = (
    "-----BEGIN PUBLIC KEY-----\n"
    "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEofflineexampleexample\n"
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


def _with_db(callback):
    schema = f"test_offline_{uuid.uuid4().hex[:8]}"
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
                await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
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
        t1 = Tenant(name=f"personal-{uuid.uuid4().hex[:6]}", mode="personal")
        t2 = Tenant(name=f"personal2-{uuid.uuid4().hex[:6]}", mode="personal")
        team = Tenant(name=f"team-{uuid.uuid4().hex[:6]}", mode="knowledge")
        db.add_all([t1, t2, team])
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
        other = User(
            name=f"other-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            tenant_id=t2.id,
            personal_tenant_id=t2.id,
        )
        team_only = User(
            name=f"team-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            tenant_id=team.id,
        )
        db.add_all([owner, other, team_only])
        await db.flush()
        db.add_all(
            [
                TenantMember(tenant_id=t1.id, user_id=owner.id, role="owner"),
                TenantMember(tenant_id=t2.id, user_id=other.id, role="owner"),
                TenantMember(tenant_id=team.id, user_id=team_only.id, role="owner"),
            ]
        )
        await db.commit()
        for row in (owner, other, team_only, t1, t2, team):
            await db.refresh(row)
        return SimpleNamespace(
            t1=t1, t2=t2, team=team, owner=owner, other=other, team_only=team_only
        )


def _token(user_id: int, tv: int = 0) -> str:
    return jwt.encode(
        {"sub": str(user_id), "tv": int(tv)}, secret_key, algorithm=algorithm
    )


def _op(
    op_id: str,
    doc_id: str,
    *,
    replica_id: str = "r1",
    kind: str = "set",
    field: str | None = None,
    value=None,
    base_op_id: str | None = None,
    clock: int | None = None,
) -> OfflineOpIn:
    return OfflineOpIn(
        op_id=op_id,
        doc_id=doc_id,
        replica_id=replica_id,
        kind=kind,
        field=field,
        value=value,
        base_op_id=base_op_id,
        clock=clock,
    )


def test_offline_authz_pack_ttl_epoch_scope_device_and_revoke():
    async def run(factory):
        seed = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, seed.owner.id)
            other = await db.get(User, seed.other.id)
            team_only = await db.get(User, seed.team_only.id)
            svc = OfflineAuthzService(db)

            issued = await svc.issue(owner, ttl_seconds=3600)
            assert issued["pack"].startswith("offp_")
            claims = decode_pack_token(issued["pack"])
            assert claims["typ"] == "offline_authz"
            assert claims["sub"] == str(owner.id)
            assert claims["tid"] == seed.t1.id
            assert claims["dev"] is None
            assert claims["scope"] == ["offline:read", "offline:write"]
            assert claims["utv"] == 0 and claims["acl_epoch"] == 0
            assert claims["jti"] == issued["jti"]
            ctx = await svc.verify(
                issued["pack"],
                user=owner,
                required_scopes=("offline:read", "offline:write"),
            )
            assert ctx.tenant_id == seed.t1.id and ctx.device_id is None
            assert ctx.has_scope("offline:write") is True

            with pytest.raises(HTTPException) as missing:
                await svc.verify(
                    issued["pack"], user=owner, required_scopes=("offline:admin",)
                )
            assert missing.value.status_code == 403
            with pytest.raises(HTTPException) as wrong_owner:
                await svc.verify(issued["pack"], user=other)
            assert wrong_owner.value.status_code == 401
            with pytest.raises(HTTPException) as wrong_tenant:
                await svc.verify(
                    issued["pack"], user=owner, tenant_id=seed.t2.id
                )
            assert wrong_tenant.value.status_code == 403

            for kwargs, status_code in (
                ({"ttl_seconds": 0}, 422),
                ({"ttl_seconds": MAX_OFFLINE_TTL_SECONDS + 1}, 422),
                ({"scopes": ("offline:read", "offline:admin")}, 422),
                ({"scopes": ()}, 422),
                ({"device_id": str(uuid.uuid4())}, 404),
                ({"device_id": "not-a-uuid"}, 404),
            ):
                with pytest.raises(HTTPException) as invalid:
                    await svc.issue(owner, **kwargs)
                assert invalid.value.status_code == status_code, kwargs
            team_only.tenant_id = seed.team.id
            with pytest.raises(HTTPException) as not_personal:
                await svc.issue(team_only)
            assert not_personal.value.status_code == 403

            # 设备绑定：轮换密钥/吊销设备会联动吊销离线授权包
            device = await DeviceService(db).register(
                owner, name="Offline Laptop", kind="desktop", public_key=PEM_KEY
            )
            bound = await svc.issue(owner, device_id=str(device.id), ttl_seconds=600)
            assert bound["device_id"] == str(device.id)
            await svc.verify(
                bound["pack"], user=owner, required_scopes=("offline:write",)
            )
            await DeviceService(db).rotate_key(owner, str(device.id), JWK_KEY)
            with pytest.raises(HTTPException) as rotated:
                await svc.verify(bound["pack"], user=owner)
            assert rotated.value.status_code == 401
            row = await db.get(OfflineAuthzPack, bound["jti"])
            await db.refresh(row)
            assert row.revoked_at is not None and row.revoke_reason == "device_key_rotated"

            bound2 = await svc.issue(owner, device_id=str(device.id))
            await svc.verify(bound2["pack"], user=owner)
            mobile = MobileDevice(
                user_id=owner.id,
                device_id=device.id,
                name="Bound Phone",
                token_hash=hash_mobile_token("amtm_" + uuid.uuid4().hex),
                token_version=0,
            )
            db.add(mobile)
            await db.commit()
            await MobileDeviceService(db).revoke_device(owner, str(mobile.id))
            with pytest.raises(HTTPException) as mobile_revoked:
                await svc.verify(bound2["pack"], user=owner)
            assert mobile_revoked.value.status_code == 401

            # TTL 过期
            ttl_pack = await svc.issue(owner, ttl_seconds=60)
            row = await db.get(OfflineAuthzPack, ttl_pack["jti"])
            row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            await db.commit()
            with pytest.raises(HTTPException) as expired:
                await svc.verify(ttl_pack["pack"], user=owner)
            assert expired.value.status_code == 401

            # 显式撤销 + 非所有者不可撤销
            rev_pack = await svc.issue(owner)
            with pytest.raises(HTTPException) as not_owner:
                await svc.revoke(other, rev_pack["jti"])
            assert not_owner.value.status_code == 404
            assert await svc.revoke(owner, rev_pack["jti"]) is True
            assert await svc.revoke(owner, rev_pack["jti"]) is False
            with pytest.raises(HTTPException) as revoked:
                await svc.verify(rev_pack["pack"], user=owner)
            assert revoked.value.status_code == 401

            # acl_epoch 变更：旧包失效且列表标记 stale，新包携带新 epoch
            epoch_pack = await svc.issue(owner)
            await db.execute(
                update(Tenant)
                .where(Tenant.id == seed.t1.id)
                .values(acl_epoch=Tenant.acl_epoch + 1)
            )
            await db.commit()
            with pytest.raises(HTTPException) as stale:
                await svc.verify(epoch_pack["pack"], user=owner)
            assert stale.value.status_code == 401
            listed = {item["jti"]: item for item in await svc.list_packs(owner)}
            assert listed[epoch_pack["jti"]]["status"] == "stale"
            fresh = await svc.issue(owner)
            assert fresh["acl_epoch"] == 1
            await svc.verify(fresh["pack"], user=owner)

            # token_version 变更：旧包失效，新包 utv 更新
            version_pack = await svc.issue(owner)
            await db.execute(
                update(User)
                .where(User.id == owner.id)
                .values(token_version=User.token_version + 1)
            )
            await db.commit()
            await db.refresh(owner)
            with pytest.raises(HTTPException) as session_changed:
                await svc.verify(version_pack["pack"], user=owner)
            assert session_changed.value.status_code == 401
            new_version_pack = await svc.issue(owner)
            await svc.verify(new_version_pack["pack"], user=owner)
            assert decode_pack_token(new_version_pack["pack"])["utv"] == 1

            # 成员资格移除：不再命中「无任何成员行」遗留兼容
            member_pack = await svc.issue(owner)
            db.add(TenantMember(tenant_id=seed.team.id, user_id=owner.id, role="member"))
            await db.commit()
            await db.execute(
                delete(TenantMember).where(
                    TenantMember.user_id == owner.id,
                    TenantMember.tenant_id == seed.t1.id,
                )
            )
            await db.commit()
            with pytest.raises(HTTPException) as member_gone:
                await svc.verify(member_pack["pack"], user=owner)
            assert member_gone.value.status_code == 401
            with pytest.raises(HTTPException) as reissue:
                await svc.issue(owner)
            assert reissue.value.status_code == 403

    _with_db(run)


def test_offline_oplog_sync_conflict_isolation_and_tenant_boundary():
    async def run(factory):
        seed = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, seed.owner.id)
            other = await db.get(User, seed.other.id)
            authz = OfflineAuthzService(db)
            sync = OfflineSyncService(db)

            doc = await sync.create_doc(
                owner, seed.t1.id, title="初始标题", body="初始正文", tags=["a"]
            )
            doc_id = doc["id"]
            assert set(doc["revisions"]) == {"title", "body", "tags"}
            assert len(set(doc["revisions"].values())) == 1
            create_op = doc["revisions"]["title"]

            pack = await authz.issue(owner, ttl_seconds=3600)
            ctx = await authz.verify(
                pack["pack"], user=owner, required_scopes=("offline:write",)
            )
            ops = [
                _op(
                    "r1-title",
                    doc_id,
                    field="title",
                    value="离线改的标题",
                    base_op_id=create_op,
                    clock=1,
                ),
                _op(
                    "r1-body",
                    doc_id,
                    field="body",
                    value="离线改的正文",
                    base_op_id=create_op,
                    clock=2,
                ),
                _op(
                    "r1-tags",
                    doc_id,
                    field="tags",
                    value=["x", "y", "x"],
                    base_op_id=create_op,
                    clock=3,
                ),
            ]
            result = await sync.sync(owner, ctx, ops)
            assert result["counts"] == {
                "accepted": 3,
                "duplicates": 0,
                "conflicts": 0,
                "rejected": 0,
            }
            assert result["docs"][0]["title"] == "离线改的标题"
            assert result["docs"][0]["body"] == "离线改的正文"
            assert result["docs"][0]["tags"] == ["x", "y"]
            assert result["docs"][0]["revisions"]["title"] == "r1-title"
            title_rev = result["docs"][0]["revisions"]["title"]

            # 重放幂等：同 op_id 不再应用
            replay = await sync.sync(owner, ctx, ops)
            assert replay["accepted"] == []
            assert sorted(replay["duplicates"]) == ["r1-body", "r1-tags", "r1-title"]
            assert replay["docs"] == []

            # 并发编辑冲突：第二分支不覆盖，操作进隔离区
            first = await sync.sync(
                owner,
                ctx,
                [
                    _op(
                        "r2-title",
                        doc_id,
                        replica_id="r2",
                        field="title",
                        value="并发 A",
                        base_op_id=title_rev,
                        clock=4,
                    )
                ],
            )
            assert first["counts"]["accepted"] == 1
            conflicted = await sync.sync(
                owner,
                ctx,
                [
                    _op(
                        "r3-title",
                        doc_id,
                        replica_id="r3",
                        field="title",
                        value="并发 B",
                        base_op_id=title_rev,
                        clock=4,
                    )
                ],
            )
            assert conflicted["counts"]["conflicts"] == 1
            assert conflicted["accepted"] == []
            conflict = conflicted["conflicts"][0]
            assert conflict["op_id"] == "r3-title"
            assert conflict["field"] == "title"
            assert conflict["current_value"] == "并发 A"
            assert conflict["incoming_value"] == "并发 B"
            assert conflict["base_op_id"] == title_rev
            assert conflict["current_op_id"] == "r2-title"
            assert conflict["reason"] == "base_mismatch"
            current = (await sync.list_docs(seed.t1.id))[0]
            assert current["title"] == "并发 A"
            open_conflicts = await sync.list_conflicts(seed.t1.id)
            assert [item["op_id"] for item in open_conflicts] == ["r3-title"]
            # 重放冲突 op 仍提示冲突、不重复落库
            again = await sync.sync(
                owner,
                ctx,
                [
                    _op(
                        "r3-title",
                        doc_id,
                        replica_id="r3",
                        field="title",
                        value="并发 B",
                        base_op_id=title_rev,
                    )
                ],
            )
            assert again["duplicates"] == ["r3-title"]
            assert len(again["conflicts"]) == 1
            log_count = len(
                (await db.execute(
                    text("SELECT id FROM offline_operation WHERE op_id='r3-title'")
                )).all()
            )
            assert log_count == 1

            resolved = await sync.resolve_conflict(
                owner, seed.t1.id, "r3-title", action="keep_current"
            )
            assert resolved["resolution"] == "keep_current"
            assert resolved["doc"] is None
            assert (await sync.list_conflicts(seed.t1.id)) == []
            all_conflicts = await sync.list_conflicts(
                seed.t1.id, unresolved_only=False
            )
            assert all_conflicts[0]["resolved_at"] is not None
            with pytest.raises(HTTPException) as twice:
                await sync.resolve_conflict(
                    owner, seed.t1.id, "r3-title", action="keep_current"
                )
            assert twice.value.status_code == 409
            with pytest.raises(HTTPException) as missing_conflict:
                await sync.resolve_conflict(
                    owner, seed.t1.id, "nope", action="apply_offline"
                )
            assert missing_conflict.value.status_code == 404

            # 应用离线冲突：显式采用离线值并更新字段版本
            cur_title_rev = (await sync.list_docs(seed.t1.id))[0]["revisions"]["title"]
            await sync.sync(
                owner,
                ctx,
                [
                    _op(
                        "r4-title",
                        doc_id,
                        replica_id="r2",
                        field="title",
                        value="当前保留",
                        base_op_id=cur_title_rev,
                        clock=5,
                    )
                ],
            )
            await sync.sync(
                owner,
                ctx,
                [
                    _op(
                        "r5-title",
                        doc_id,
                        replica_id="r3",
                        field="title",
                        value="采用离线",
                        base_op_id=cur_title_rev,
                        clock=5,
                    )
                ],
            )
            applied = await sync.resolve_conflict(
                owner, seed.t1.id, "r5-title", action="apply_offline"
            )
            assert applied["resolution"] == "apply_offline"
            assert applied["doc"]["title"] == "采用离线"
            assert applied["doc"]["revisions"]["title"] == "r5-title"
            # 基于新版本继续写成功
            tail = await sync.sync(
                owner,
                ctx,
                [
                    _op(
                        "r6-title",
                        doc_id,
                        field="title",
                        value="新版本继续",
                        base_op_id="r5-title",
                        clock=6,
                    )
                ],
            )
            assert tail["accepted"] == ["r6-title"]
            assert tail["docs"][0]["title"] == "新版本继续"

            # 离线新建文档 + 同批 set，基于 create op_id
            new_doc_id = str(uuid.uuid4())
            created = await sync.sync(
                owner,
                ctx,
                [
                    _op(
                        "c1",
                        new_doc_id,
                        replica_id="phone",
                        kind="create",
                        value={"title": "初稿", "body": "离线记录", "tags": ["p"]},
                        clock=1,
                    ),
                    _op(
                        "s1",
                        new_doc_id,
                        replica_id="phone",
                        field="title",
                        value="离线定稿",
                        base_op_id="c1",
                        clock=2,
                    ),
                ],
            )
            assert created["accepted"] == ["c1", "s1"]
            by_id = {item["id"]: item for item in await sync.list_docs(seed.t1.id)}
            assert by_id[new_doc_id]["title"] == "离线定稿"
            assert by_id[new_doc_id]["body"] == "离线记录"
            assert by_id[new_doc_id]["revisions"]["title"] == "s1"
            # 重复 create 同一 doc → 冲突隔离
            dup_create = await sync.sync(
                owner,
                ctx,
                [
                    _op(
                        "c2",
                        new_doc_id,
                        kind="create",
                        value={"title": "覆盖", "body": "覆盖", "tags": []},
                    )
                ],
            )
            assert dup_create["counts"]["conflicts"] == 1
            assert dup_create["conflicts"][0]["reason"] == "doc_exists"
            assert by_id[new_doc_id]["title"] == "离线定稿"

            # 语义校验失败与不存在文档：拒绝并留 rejection 事实
            rejected = await sync.sync(
                owner,
                ctx,
                [
                    _op(
                        "bad-body",
                        doc_id,
                        field="body",
                        value=123,
                        base_op_id="anything",
                    ),
                    _op(
                        "missing-doc",
                        str(uuid.uuid4()),
                        field="title",
                        value="x",
                        base_op_id=None,
                    ),
                    _op(
                        "too-many-tags",
                        doc_id,
                        field="tags",
                        value=[f"t{i}" for i in range(33)],
                        base_op_id="anything",
                    ),
                ],
            )
            assert rejected["counts"]["rejected"] == 3
            reasons = {item["op_id"]: item["reason"] for item in rejected["rejected"]}
            assert "body 必须是字符串" in reasons["bad-body"]
            assert reasons["missing-doc"] == "doc_not_found"
            assert "tags 不能超过 32 个" in reasons["too-many-tags"]

            # 另一个个人租户看不到也改不到本租户文档
            other_pack = await authz.issue(other, ttl_seconds=3600)
            other_ctx = await authz.verify(
                other_pack["pack"], user=other, required_scopes=("offline:write",)
            )
            cross = await sync.sync(
                other,
                other_ctx,
                [
                    _op(
                        "cross-op",
                        doc_id,
                        field="title",
                        value="越权",
                        base_op_id="x",
                    )
                ],
            )
            assert cross["counts"]["rejected"] == 1
            assert cross["rejected"][0]["reason"] == "doc_not_found"
            assert await sync.list_docs(seed.t2.id) == []
            refreshed = {
                item["id"]: item for item in await sync.list_docs(seed.t1.id)
            }
            assert refreshed[doc_id]["title"] == "新版本继续"

            audits = (
                await db.execute(
                    text(
                        "SELECT action FROM plugin_audit WHERE profile='offline'"
                    )
                )
            ).scalars().all()
            assert {"sync", "conflict_resolve"} <= set(audits)

    _with_db(run)


def test_tenant_key_hierarchy_and_encrypted_backup_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setattr(backup_module, "doc_addr", str(tmp_path))

    async def run(factory):
        seed = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, seed.owner.id)
            other = await db.get(User, seed.other.id)
            personal = PersonalService(db)
            await personal.append(
                seed.t1.id,
                PersonalLedgerIn(text="离线前记下的一句机密原话", actor="哥哥"),
            )
            db.add(
                PersonalHouse(
                    tenant_id=seed.t1.id,
                    source="test",
                    data={"rooms": [{"topic": "机密房间"}], "events": []},
                )
            )
            await db.commit()
            doc = await OfflineSyncService(db).create_doc(
                owner,
                seed.t1.id,
                title="离线备份标题",
                body="机密离线正文-不落明文",
                tags=["secret"],
            )
            keys = TenantKeyService(db)
            backups = BackupService(db)
            info = await keys.get_info(seed.t1.id)
            assert info["initialized"] is False and info["versions"] == []

            created = await backups.create(owner, seed.t1.id)
            assert created["key_version"] == 1
            assert created["counts"] == {
                "ledger_rows": 1,
                "docs": 1,
                "has_house": True,
            }
            assert created["cipher"] == "AES-256-GCM"
            path = tmp_path / "offline_backups" / created["name"]
            assert path.is_file()
            raw = path.read_text(encoding="utf-8")
            # 密文文件不含明文账本/正文/房间；响应只暴露元数据与密文
            for secret_text in (
                "离线前记下的一句机密原话",
                "机密离线正文-不落明文",
                "离线备份标题",
                "机密房间",
            ):
                assert secret_text not in raw
            envelope = json.loads(raw)
            assert envelope["kind"] == "ametrine_offline_backup"
            assert envelope["key_version"] == 1 and envelope["ciphertext"]
            assert "wrapped_key" not in raw

            payload = await backups.decrypt(seed.t1.id, created["name"])
            assert payload["tenant_id"] == seed.t1.id
            assert payload["key_version"] == 1 and payload["space"] == "personal"
            assert payload["ledger"][0]["text"] == "离线前记下的一句机密原话"
            assert payload["docs"][0]["id"] == doc["id"]
            assert payload["docs"][0]["body"] == "机密离线正文-不落明文"
            assert payload["house"]["rooms"][0]["topic"] == "机密房间"
            verified = await backups.verify(seed.t1.id, created["name"])
            assert verified["ok"] is True
            assert verified["ledger_rows"] == 1 and verified["docs"] == 1
            assert verified["has_house"] is True

            # 密钥层级：根密钥 32 字节信封加密；空间密钥由根密钥派生
            info = await keys.get_info(seed.t1.id)
            assert info["initialized"] is True
            assert info["active_version"] == 1
            assert info["spaces"] == ["personal"]
            assert info["versions"][0]["status"] == "active"
            assert "wrapped_key" not in json.dumps(info)

            # CLI 恢复：只允许空账本租户；账本链与文档内容可还原；再次恢复拒绝
            restored = await backups.restore_into_empty_tenant(
                payload,
                target_tenant_id=seed.t2.id,
                owner_user_id=other.id,
            )
            assert restored["ledger_rows"] == 1 and restored["docs"] == 1
            assert restored["verify"]["verdict"] == "ledger_ok"
            restored_docs = await OfflineSyncService(db).list_docs(seed.t2.id)
            assert restored_docs[0]["body"] == "机密离线正文-不落明文"
            assert restored_docs[0]["id"] != doc["id"]
            with pytest.raises(ValueError):
                await backups.restore_into_empty_tenant(
                    payload,
                    target_tenant_id=seed.t2.id,
                    owner_user_id=other.id,
                )

            # 轮换后新备份 v2；旧备份仍可用保留的 v1 解密
            rotated = await keys.rotate(owner, seed.t1.id)
            assert rotated["active_version"] == 2
            assert rotated["rotated_to"] == 2
            statuses = {row["version"]: row["status"] for row in rotated["versions"]}
            assert statuses == {1: "retired", 2: "active"}
            created2 = await backups.create(owner, seed.t1.id)
            assert created2["key_version"] == 2
            assert (await backups.decrypt(seed.t1.id, created["name"]))["key_version"] == 1
            payload2 = await backups.decrypt(seed.t1.id, created2["name"])
            assert payload2["key_version"] == 2
            listed = await backups.list_backups(seed.t1.id)
            assert {item["name"] for item in listed} == {
                created["name"],
                created2["name"],
            }
            assert all("Ciphertext" not in json.dumps(item) for item in listed)

            # 篡改密文被 GCM 校验拒绝
            import base64

            tampered = dict(envelope)
            ct = bytearray(base64.b64decode(tampered["ciphertext"]))
            ct[0] ^= 0xFF
            tampered["ciphertext"] = base64.b64encode(bytes(ct)).decode()
            tampered_path = tmp_path / "offline_backups" / created2["name"]
            tampered_path.write_text(
                json.dumps(tampered), encoding="utf-8"
            )
            with pytest.raises(HTTPException) as bad:
                await backups.decrypt(seed.t1.id, created2["name"])
            assert bad.value.status_code == 400

            # 另一租户/路径穿越拿不到也解不开
            assert backups.path_for(seed.t2.id, created["name"]) is None
            assert backups.path_for(seed.t1.id, "../offline-backups.json") is None
            assert await backups.list_backups(seed.t2.id) == []
            with pytest.raises(HTTPException) as cross:
                await backups.decrypt(seed.t2.id, created["name"])
            assert cross.value.status_code == 404
            with pytest.raises(HTTPException) as missing:
                await backups.decrypt(seed.t1.id, "offline-backup-t1-v1-nope.json")
            assert missing.value.status_code == 404
            assert other.id != owner.id

    _with_db(run)


def test_offline_http_api_routes_auth_and_end_to_end_sync():
    schema = f"test_offline_api_{uuid.uuid4().hex[:8]}"
    base = make_url(postgre_addr)
    admin = create_async_engine(base)
    engine = create_async_engine(
        base,
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def override_db():
        async with factory() as db:
            yield db

    async def run():
        async with admin.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        try:
            async with engine.begin() as conn:
                await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
                await conn.run_sync(
                    lambda sync_conn: Base.metadata.create_all(
                        sync_conn, checkfirst=False
                    )
                )
            seed = await _seed(factory)
            app.dependency_overrides[get_relation_db] = override_db
            transport = httpx.ASGITransport(app=app)
            try:
                async with httpx.AsyncClient(
                    transport=transport, base_url="http://test"
                ) as client:
                    headers = {"Authorization": f"Bearer {_token(seed.owner.id)}"}
                    # 未登录全部 401
                    for method, path in (
                        ("GET", "/api/offline/overview"),
                        ("POST", "/api/offline/packs"),
                        ("POST", "/api/offline/sync"),
                        ("GET", "/api/offline/backups"),
                    ):
                        resp = await client.request(method, path)
                        assert resp.status_code == 401, path

                    overview = await client.get(
                        "/api/offline/overview", headers=headers
                    )
                    assert overview.status_code == 200
                    data = overview.json()["data"]
                    assert data["tenant_id"] == seed.t1.id
                    assert data["packs"] == [] and data["docs"] == []
                    assert data["key"]["initialized"] is False
                    assert data["limits"]["max_ttl_seconds"] == MAX_OFFLINE_TTL_SECONDS

                    created_doc = await client.post(
                        "/api/offline/docs",
                        headers=headers,
                        json={"title": "在线文档", "body": "初始内容", "tags": ["a"]},
                    )
                    assert created_doc.status_code == 200
                    doc = created_doc.json()["data"]
                    doc_id = doc["id"]
                    assert set(doc["revisions"]) == {"title", "body", "tags"}

                    issued = await client.post(
                        "/api/offline/packs",
                        headers=headers,
                        json={"ttl_seconds": 3600},
                    )
                    assert issued.status_code == 200
                    pack_data = issued.json()["data"]
                    assert pack_data["pack"].startswith("offp_")
                    assert pack_data["snapshot"]["docs"][0]["id"] == doc_id
                    jti = pack_data["jti"]

                    packs = await client.get("/api/offline/packs", headers=headers)
                    assert packs.status_code == 200
                    assert packs.json()["data"][0]["jti"] == jti
                    assert packs.json()["data"][0]["status"] == "active"

                    read_pack = await client.post(
                        "/api/offline/packs",
                        headers=headers,
                        json={
                            "ttl_seconds": 3600,
                            "scopes": ["offline:read"],
                            "include_snapshot": False,
                        },
                    )
                    read_token = read_pack.json()["data"]["pack"]
                    denied_scope = await client.post(
                        "/api/offline/sync",
                        headers=headers,
                        json={
                            "pack": read_token,
                            "ops": [
                                {
                                    "op_id": "scope-op",
                                    "doc_id": doc_id,
                                    "field": "title",
                                    "value": "越权",
                                    "base_op_id": doc["revisions"]["title"],
                                }
                            ],
                        },
                    )
                    assert denied_scope.status_code == 403

                    sync = await client.post(
                        "/api/offline/sync",
                        headers=headers,
                        json={
                            "pack": pack_data["pack"],
                            "ops": [
                                {
                                    "op_id": "api-op-1",
                                    "doc_id": doc_id,
                                    "field": "title",
                                    "value": "API 离线更新",
                                    "base_op_id": doc["revisions"]["title"],
                                    "replica_id": "web",
                                }
                            ],
                        },
                    )
                    assert sync.status_code == 200
                    sync_data = sync.json()["data"]
                    assert sync_data["accepted"] == ["api-op-1"]
                    assert sync_data["docs"][0]["title"] == "API 离线更新"
                    new_rev = sync_data["docs"][0]["revisions"]["title"]

                    # 撤销授权包后重连同步被拒绝
                    revoked = await client.delete(
                        f"/api/offline/packs/{jti}", headers=headers
                    )
                    assert revoked.status_code == 200
                    assert revoked.json()["data"]["revoked"] is True
                    old_pack_sync = await client.post(
                        "/api/offline/sync",
                        headers=headers,
                        json={
                            "pack": pack_data["pack"],
                            "ops": [
                                {
                                    "op_id": "after-revoke",
                                    "doc_id": doc_id,
                                    "field": "body",
                                    "value": "x",
                                    "base_op_id": doc["revisions"]["body"],
                                }
                            ],
                        },
                    )
                    assert old_pack_sync.status_code == 401

                    # acl_epoch 变更：旧包 stale/401，新包成功
                    epoch_pack = (
                        await client.post(
                            "/api/offline/packs",
                            headers=headers,
                            json={"ttl_seconds": 3600, "include_snapshot": False},
                        )
                    ).json()["data"]
                    async with factory() as db:
                        await db.execute(
                            update(Tenant)
                            .where(Tenant.id == seed.t1.id)
                            .values(acl_epoch=Tenant.acl_epoch + 1)
                        )
                        await db.commit()
                    stale_sync = await client.post(
                        "/api/offline/sync",
                        headers=headers,
                        json={
                            "pack": epoch_pack["pack"],
                            "ops": [
                                {
                                    "op_id": "after-epoch",
                                    "doc_id": doc_id,
                                    "field": "title",
                                    "value": "旧 epoch",
                                    "base_op_id": new_rev,
                                }
                            ],
                        },
                    )
                    assert stale_sync.status_code == 401
                    packs_now = (
                        await client.get("/api/offline/packs", headers=headers)
                    ).json()["data"]
                    assert {
                        item["jti"]: item["status"] for item in packs_now
                    }[epoch_pack["jti"]] == "stale"
                    fresh_pack = (
                        await client.post(
                            "/api/offline/packs",
                            headers=headers,
                            json={"ttl_seconds": 3600, "include_snapshot": False},
                        )
                    ).json()["data"]
                    assert fresh_pack["acl_epoch"] == 1
                    fresh_sync = await client.post(
                        "/api/offline/sync",
                        headers=headers,
                        json={
                            "pack": fresh_pack["pack"],
                            "ops": [
                                {
                                    "op_id": "new-epoch",
                                    "doc_id": doc_id,
                                    "field": "title",
                                    "value": "新 epoch 标题",
                                    "base_op_id": new_rev,
                                }
                            ],
                        },
                    )
                    assert fresh_sync.status_code == 200
                    fresh_rev = fresh_sync.json()["data"]["docs"][0]["revisions"][
                        "title"
                    ]

                    # 设备绑定授权包：轮换设备公钥后包被撤销
                    device_resp = await client.post(
                        "/api/devices",
                        headers=headers,
                        json={"name": "Offline Desktop", "kind": "desktop"},
                    )
                    assert device_resp.status_code == 200
                    device_id = device_resp.json()["data"]["id"]
                    bound_pack = (
                        await client.post(
                            "/api/offline/packs",
                            headers=headers,
                            json={
                                "ttl_seconds": 3600,
                                "device_id": device_id,
                                "include_snapshot": False,
                            },
                        )
                    ).json()["data"]
                    rotated = await client.post(
                        f"/api/devices/{device_id}/keys",
                        headers=headers,
                        json={"public_key": PEM_KEY},
                    )
                    assert rotated.status_code == 200
                    bound_sync = await client.post(
                        "/api/offline/sync",
                        headers=headers,
                        json={
                            "pack": bound_pack["pack"],
                            "ops": [
                                {
                                    "op_id": "after-rotate",
                                    "doc_id": doc_id,
                                    "field": "body",
                                    "value": "x",
                                    "base_op_id": doc["revisions"]["body"],
                                }
                            ],
                        },
                    )
                    assert bound_sync.status_code == 401

                    # 冲突隔离与处理 API
                    conflict_pack = (
                        await client.post(
                            "/api/offline/packs",
                            headers=headers,
                            json={"ttl_seconds": 3600, "include_snapshot": False},
                        )
                    ).json()["data"]
                    win = await client.post(
                        "/api/offline/sync",
                        headers=headers,
                        json={
                            "pack": conflict_pack["pack"],
                            "ops": [
                                {
                                    "op_id": "win-op",
                                    "doc_id": doc_id,
                                    "field": "title",
                                    "value": "并发赢家",
                                    "base_op_id": fresh_rev,
                                    "replica_id": "r1",
                                }
                            ],
                        },
                    )
                    assert win.status_code == 200
                    loser = await client.post(
                        "/api/offline/sync",
                        headers=headers,
                        json={
                            "pack": conflict_pack["pack"],
                            "ops": [
                                {
                                    "op_id": "lose-op",
                                    "doc_id": doc_id,
                                    "field": "title",
                                    "value": "并发输家",
                                    "base_op_id": fresh_rev,
                                    "replica_id": "r2",
                                }
                            ],
                        },
                    )
                    assert loser.status_code == 200
                    assert loser.json()["data"]["counts"]["conflicts"] == 1
                    conflicts = await client.get(
                        "/api/offline/conflicts", headers=headers
                    )
                    assert conflicts.status_code == 200
                    assert conflicts.json()["data"][0]["op_id"] == "lose-op"
                    resolved = await client.post(
                        "/api/offline/conflicts/lose-op/resolve",
                        headers=headers,
                        json={"action": "keep_current"},
                    )
                    assert resolved.status_code == 200
                    assert resolved.json()["data"]["resolution"] == "keep_current"
                    assert (
                        await client.get(
                            "/api/offline/conflicts", headers=headers
                        )
                    ).json()["data"] == []

                    # 会话版本变更：旧包重连失效，新 token 也需重签包
                    version_pack = (
                        await client.post(
                            "/api/offline/packs",
                            headers=headers,
                            json={"ttl_seconds": 3600, "include_snapshot": False},
                        )
                    ).json()["data"]
                    async with factory() as db:
                        await db.execute(
                            update(User)
                            .where(User.id == seed.owner.id)
                            .values(token_version=User.token_version + 1)
                        )
                        await db.commit()
                    old_token_resp = await client.get(
                        "/api/offline/overview", headers=headers
                    )
                    assert old_token_resp.status_code == 401
                    new_headers = {
                        "Authorization": f"Bearer {_token(seed.owner.id, tv=1)}"
                    }
                    session_changed = await client.post(
                        "/api/offline/sync",
                        headers=new_headers,
                        json={
                            "pack": version_pack["pack"],
                            "ops": [],
                        },
                    )
                    assert session_changed.status_code == 401
                    bad_pack = await client.post(
                        "/api/offline/sync",
                        headers=new_headers,
                        json={"pack": "offp_not-a-jwt", "ops": []},
                    )
                    assert bad_pack.status_code == 401

                    # 密钥与加密备份 API
                    keys = await client.get("/api/offline/keys", headers=new_headers)
                    assert keys.status_code == 200
                    assert keys.json()["data"]["initialized"] is False
                    rotated_key = await client.post(
                        "/api/offline/keys/rotate", headers=new_headers
                    )
                    assert rotated_key.status_code == 200
                    key_data = rotated_key.json()["data"]
                    assert key_data["active_version"] == 1
                    assert "wrapped_key" not in json.dumps(key_data)
                    created_backup = await client.post(
                        "/api/offline/backups", headers=new_headers
                    )
                    assert created_backup.status_code == 200
                    backup_data = created_backup.json()["data"]
                    name = backup_data["name"]
                    assert backup_data["key_version"] == 1
                    assert backup_data["counts"]["docs"] == 1
                    listed_backups = await client.get(
                        "/api/offline/backups", headers=new_headers
                    )
                    assert listed_backups.status_code == 200
                    assert listed_backups.json()["data"][0]["name"] == name
                    downloaded = await client.get(
                        f"/api/offline/backups/{name}", headers=new_headers
                    )
                    assert downloaded.status_code == 200
                    assert "AES-256-GCM" in downloaded.text
                    assert "API 离线更新" not in downloaded.text
                    assert "新 epoch 标题" not in downloaded.text
                    assert "在线文档" not in downloaded.text
                    verified = await client.get(
                        f"/api/offline/backups/{name}/verify", headers=new_headers
                    )
                    assert verified.status_code == 200
                    verify_data = verified.json()["data"]
                    assert verify_data["ok"] is True
                    assert verify_data["key_version"] == 1
                    assert verify_data["docs"] == 1
                    assert (
                        await client.get(
                            "/api/offline/backups/not-a-backup.json",
                            headers=new_headers,
                        )
                    ).status_code == 404
                    # 其他账号访问本租户包/备份被拒
                    other_headers = {
                        "Authorization": f"Bearer {_token(seed.other.id)}"
                    }
                    overview_other = await client.get(
                        "/api/offline/overview", headers=other_headers
                    )
                    assert overview_other.status_code == 200
                    assert overview_other.json()["data"]["tenant_id"] == seed.t2.id
                    assert overview_other.json()["data"]["docs"] == []
                    cross_pack = await client.post(
                        "/api/offline/sync",
                        headers=other_headers,
                        json={
                            "pack": fresh_pack["pack"],
                            "ops": [],
                        },
                    )
                    assert cross_pack.status_code == 401
                    assert (
                        await client.get(
                            f"/api/offline/backups/{name}",
                            headers=other_headers,
                        )
                    ).status_code == 404
            finally:
                app.dependency_overrides.pop(get_relation_db, None)
        finally:
            await engine.dispose()
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin.dispose()

    asyncio.run(run())


def test_offline_routes_registered():
    paths = app.openapi()["paths"]
    assert "post" in paths["/api/offline/packs"]
    assert "post" in paths["/api/offline/sync"]
    assert "get" in paths["/api/offline/conflicts"]
    assert "post" in paths["/api/offline/keys/rotate"]
    assert "post" in paths["/api/offline/backups"]
    assert "get" in paths["/api/offline/backups/{name}"]

def test_encrypted_backup_restore_rebuilds_memory_projection(monkeypatch, tmp_path):
    monkeypatch.setattr(backup_module, "doc_addr", str(tmp_path))

    async def run(factory):
        seed = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, seed.owner.id)
            other = await db.get(User, seed.other.id)
            from src.personal.projection import MemoryProjection

            projection = MemoryProjection(db)
            remembered = await projection.remember(
                seed.t1.id,
                actor="哥哥",
                text="我喜欢喝乌龙茶",
                memory_type="preference",
                evidence=[{"source_kind": "message", "source_id": "m-backup-1", "quote": "我喜欢喝乌龙茶"}],
            )
            backups = BackupService(db)
            created = await backups.create(owner, seed.t1.id)
            assert created["counts"]["ledger_rows"] >= 1
            payload = await backups.decrypt(seed.t1.id, created["name"])
            assert any(row.get("kind") == "memory" for row in payload["ledger"])

            restored = await backups.restore_into_empty_tenant(
                payload,
                target_tenant_id=seed.t2.id,
                owner_user_id=other.id,
            )
            assert restored["verify"]["verdict"] == "ledger_ok"
            assert restored["memory_items"] >= 1
            listed = await MemoryProjection(db).list_items(seed.t2.id, status="active")
            restored_texts = [it["text"] for it in listed["items"]]
            assert "我喜欢喝乌龙茶" in restored_texts
            rebuilt_item = next(it for it in listed["items"] if "乌龙茶" in it["text"])
            # Restoring into a second tenant in the same DB remaps the item id instead of
            # aliasing the source tenant's row.
            assert rebuilt_item["id"] != remembered.id
            assert rebuilt_item["evidence"][0]["source_id"] == "m-backup-1"
            # Source tenant still owns its original row untouched.
            source_active = await MemoryProjection(db).list_items(seed.t1.id, status="active")
            assert any(it["id"] == remembered.id for it in source_active["items"])

    _with_db(run)
