"""Step 6：跨租户共享合同、能力令牌、密钥包裹/轮换/撤销与 e2ee-space 降级。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from jose import jwt
from sqlalchemy import select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from main import app
from src.capability.device import DeviceService
from src.capability.service import decode_capability_token
from src.client import get_relation_db
from src.config import algorithm, postgre_addr, secret_key
from src.models import (
    Base,
    Collection,
    Database,
    Device,
    Document,
    Role,
    ShareContract,
    ShareContractKey,
    Tenant,
    TenantMember,
    User,
)
from src.offline import crypto
from src.share import keywrap
from src.share.dto import ShareContractCreateIn
from src.share.service import ShareContractService, mode_capabilities
from src.user.permissions.service import PermissionService, accessible_database_ids

PEM_KEY = (
    "-----BEGIN PUBLIC KEY-----\n"
    "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEshareexampleexample\n"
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
    schema = f"test_share_{uuid.uuid4().hex[:8]}"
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
        t_owner = Tenant(name=f"owner-t-{uuid.uuid4().hex[:6]}", mode="knowledge")
        t_grantee = Tenant(name=f"grantee-t-{uuid.uuid4().hex[:6]}", mode="knowledge")
        t_third = Tenant(name=f"third-t-{uuid.uuid4().hex[:6]}", mode="knowledge")
        db.add_all([t_owner, t_grantee, t_third])
        await db.flush()
        owner = User(
            name=f"owner-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            tenant_id=t_owner.id,
            personal_tenant_id=t_owner.id,
        )
        owner_member = User(
            name=f"owner-member-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            tenant_id=t_owner.id,
            personal_tenant_id=t_owner.id,
        )
        grantee = User(
            name=f"grantee-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            tenant_id=t_grantee.id,
            personal_tenant_id=t_grantee.id,
        )
        grantee_member = User(
            name=f"grantee-member-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            tenant_id=t_grantee.id,
            personal_tenant_id=t_grantee.id,
        )
        third = User(
            name=f"third-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            tenant_id=t_third.id,
            personal_tenant_id=t_third.id,
        )
        db.add_all([owner, owner_member, grantee, grantee_member, third])
        await db.flush()
        db.add_all(
            [
                TenantMember(tenant_id=t_owner.id, user_id=owner.id, role="owner"),
                TenantMember(tenant_id=t_owner.id, user_id=owner_member.id, role="member"),
                TenantMember(tenant_id=t_grantee.id, user_id=grantee.id, role="owner"),
                TenantMember(
                    tenant_id=t_grantee.id, user_id=grantee_member.id, role="member"
                ),
                TenantMember(tenant_id=t_third.id, user_id=third.id, role="owner"),
            ]
        )
        db_owner = Database(
            name=f"kb-owner-{uuid.uuid4().hex[:8]}",
            description="owner kb",
            tenant_id=t_owner.id,
            is_active=True,
        )
        db_grantee = Database(
            name=f"kb-grantee-{uuid.uuid4().hex[:8]}",
            description="grantee kb",
            tenant_id=t_grantee.id,
            is_active=True,
        )
        db.add_all([db_owner, db_grantee])
        await db.flush()
        collection = Collection(name=f"col-{uuid.uuid4().hex[:8]}", database_id=db_owner.id)
        db.add(collection)
        await db.flush()
        document = Document(
            title="共享文档",
            uploader="owner",
            collection_id=collection.id,
        )
        db.add(document)
        await db.commit()
        for row in (owner, owner_member, grantee, grantee_member, third, db_owner, db_grantee):
            await db.refresh(row)
        await db.refresh(collection)
        await db.refresh(document)
        return SimpleNamespace(
            t_owner=t_owner,
            t_grantee=t_grantee,
            t_third=t_third,
            owner=owner,
            owner_member=owner_member,
            grantee=grantee,
            grantee_member=grantee_member,
            third=third,
            db_owner=db_owner,
            db_grantee=db_grantee,
            collection=collection,
            document=document,
        )


def _token(user_id: int, tv: int = 0) -> str:
    return jwt.encode(
        {"sub": str(user_id), "tv": int(tv)}, secret_key, algorithm=algorithm
    )


def test_trusted_share_contract_lifecycle_permissions_key_rotation_and_revoke():
    async def run(factory):
        seed = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, seed.owner.id)
            owner_member = await db.get(User, seed.owner_member.id)
            grantee = await db.get(User, seed.grantee.id)
            grantee_member = await db.get(User, seed.grantee_member.id)
            third = await db.get(User, seed.third.id)
            db_owner = await db.get(Database, seed.db_owner.id)
            service = ShareContractService(db)
            perm = PermissionService(db)

            # 未共享前，对方租户完全不可见
            assert await perm.can_read_database(grantee.id, db_owner.name) is False
            assert seed.db_owner.id not in await accessible_database_ids(db, grantee.id)

            for actor, kwargs, status_code in (
                (
                    owner_member,
                    dict(
                        grantee_tenant_id=seed.t_grantee.id,
                        resource_id=str(db_owner.id),
                        mode="trusted_local_node",
                        scopes=["read"],
                    ),
                    403,
                ),
                (
                    owner,
                    dict(
                        grantee_tenant_id=seed.t_grantee.id,
                        resource_id=str(seed.db_grantee.id),
                        mode="trusted_local_node",
                        scopes=["read"],
                    ),
                    404,
                ),
                (
                    owner,
                    dict(
                        grantee_tenant_id=seed.t_owner.id,
                        resource_id=str(db_owner.id),
                        mode="trusted_local_node",
                        scopes=["read"],
                    ),
                    422,
                ),
                (
                    owner,
                    dict(
                        grantee_tenant_id=999999,
                        resource_id=str(db_owner.id),
                        mode="trusted_local_node",
                        scopes=["read"],
                    ),
                    404,
                ),
                (
                    owner,
                    dict(
                        grantee_tenant_id=seed.t_grantee.id,
                        resource_id=str(db_owner.id),
                        mode="weird_mode",
                        scopes=["read"],
                    ),
                    422,
                ),
                (
                    owner,
                    dict(
                        grantee_tenant_id=seed.t_grantee.id,
                        resource_id=str(db_owner.id),
                        mode="trusted_local_node",
                        scopes=[],
                    ),
                    422,
                ),
                (
                    owner,
                    dict(
                        grantee_tenant_id=seed.t_grantee.id,
                        resource_id=str(db_owner.id),
                        mode="trusted_local_node",
                        scopes=["write"],
                    ),
                    422,
                ),
                (
                    owner,
                    dict(
                        grantee_tenant_id=seed.t_grantee.id,
                        resource_id=str(db_owner.id),
                        mode="trusted_local_node",
                        scopes=["read", "manage"],
                    ),
                    422,
                ),
                (
                    owner,
                    dict(
                        grantee_tenant_id=seed.t_grantee.id,
                        resource_id=str(db_owner.id),
                        mode="trusted_local_node",
                        scopes=["read"],
                        expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
                    ),
                    422,
                ),
            ):
                with pytest.raises(HTTPException) as bad:
                    await service.create_contract(actor, **kwargs)
                assert bad.value.status_code == status_code, kwargs

            future = datetime.now(timezone.utc) + timedelta(days=2)
            contract = await service.create_contract(
                owner,
                grantee_tenant_id=seed.t_grantee.id,
                resource_id=str(db_owner.id),
                mode="trusted_local_node",
                scopes=["read"],
                expires_at=future,
            )
            cid = contract["id"]
            assert contract["status"] == "pending"
            assert contract["key_version"] == 1
            assert contract["key_wrap_scheme"] == "tenant_key_wrap"
            assert contract["capabilities"]["server_key_escrow"] is True
            assert contract["capabilities"]["server_can_decrypt"] is True
            assert contract["degraded"] == []
            assert contract["synced_plaintext_recallable"] is False
            assert "无法物理收回" in contract["notice"]
            assert "无法物理收回" in contract["recall_notice"]
            assert "wrapped_key" not in json.dumps(contract)

            # 重复 pending/active 合同拒绝
            with pytest.raises(HTTPException) as dup:
                await service.create_contract(
                    owner,
                    grantee_tenant_id=seed.t_grantee.id,
                    resource_id=str(db_owner.id),
                    mode="trusted_local_node",
                    scopes=["read"],
                )
            assert dup.value.status_code == 409

            received = await service.list_contracts(grantee, direction="received")
            assert [item["id"] for item in received] == [cid]
            owned = await service.list_contracts(owner, direction="owned")
            assert [item["id"] for item in owned] == [cid]
            assert await service.list_contracts(third, direction="all") == []

            # 未接受前不授予资源权限，也不能签能力令牌
            assert await perm.can_read_database(grantee.id, db_owner.name) is False
            assert seed.db_owner.id not in await accessible_database_ids(db, grantee.id)
            with pytest.raises(HTTPException) as pending_cap:
                await service.issue_capability(grantee, cid)
            assert pending_cap.value.status_code == 409

            with pytest.raises(HTTPException) as member_accept:
                await service.accept_contract(grantee_member, cid)
            assert member_accept.value.status_code == 403
            with pytest.raises(HTTPException) as owner_accept:
                await service.accept_contract(owner, cid)
            assert owner_accept.value.status_code == 403
            with pytest.raises(HTTPException) as third_accept:
                await service.accept_contract(third, cid)
            assert third_accept.value.status_code == 404

            accepted = await service.accept_contract(grantee, cid)
            assert accepted["status"] == "active"
            assert accepted["accepted_by"] == grantee.id

            # 可信本地节点：grantee 租户活动成员按 scope 获得库级读权限（含集合/文档继承）
            assert await perm.can_read_database(grantee.id, db_owner.name) is True
            assert await perm.can_read_database(grantee_member.id, db_owner.name) is True
            assert await perm.can_write_database(grantee.id, db_owner.name) is False
            assert await perm.can_manage_database(grantee.id, db_owner.name) is False
            assert seed.db_owner.id in await accessible_database_ids(db, grantee.id)
            assert await perm.can_access_collection(grantee.id, seed.collection.name) is True
            assert await perm.can_access_document(grantee.id, str(seed.document.id)) is True
            assert await perm.can_read_database(third.id, db_owner.name) is False

            # 任意授权租户成员可签能力令牌；owner 侧不能签
            with pytest.raises(HTTPException) as wrong_side_cap:
                await service.issue_capability(owner, cid)
            assert wrong_side_cap.value.status_code == 403
            with pytest.raises(HTTPException) as extra_scope:
                await service.issue_capability(grantee_member, cid, scopes=["read", "write"])
            assert extra_scope.value.status_code == 403
            cap = await service.issue_capability(grantee_member, cid)
            assert cap["token"].startswith("cap_")
            payload = decode_capability_token(cap["token"])
            assert payload["aud"] == "share.contract"
            assert payload["scope"] == ["share:read"]
            assert payload["tid"] == seed.t_grantee.id
            assert payload["sub"] == str(grantee_member.id)
            assert payload["act"] == [{"type": "share_contract", "id": cid}]
            assert cap["key_version"] == 1 and cap["degraded"] == []

            key = await service.access_key(cap["token"], cid)
            assert key["mode"] == "trusted_local_node"
            assert key["opaque"] is False and key["key_version"] == 1
            raw = base64.b64decode(key["share_key"])
            assert len(raw) == 32
            assert key["capabilities"]["server_can_decrypt"] is True
            assert key["degraded"] == []
            same_key = await service.access_key(cap["token"], cid)
            assert same_key["share_key"] == key["share_key"]
            with pytest.raises(HTTPException) as trusted_content:
                await service.access_content(cap["token"], cid)
            assert trusted_content.value.status_code == 409

            # 非 owner 管理员不能轮换；服务端轮换产生新密钥并让旧能力令牌失效
            with pytest.raises(HTTPException) as member_rotate:
                await service.rotate_key(owner_member, cid)
            assert member_rotate.value.status_code == 403
            with pytest.raises(HTTPException) as grantee_rotate:
                await service.rotate_key(grantee, cid)
            assert grantee_rotate.value.status_code == 403
            rotated = await service.rotate_key(owner, cid)
            assert rotated["contract"]["key_version"] == 2
            assert rotated["previous_version"] == 1
            assert rotated["key"]["version"] == 2
            assert rotated["key"]["revoked_at"] is None
            old_key_row = await db.get(ShareContractKey, (uuid.UUID(cid), 1))
            await db.refresh(old_key_row)
            assert old_key_row.revoked_at is not None
            assert old_key_row.revoke_reason == "key_rotated"
            with pytest.raises(HTTPException) as stale_cap:
                await service.access_key(cap["token"], cid)
            assert stale_cap.value.status_code == 401
            cap2 = await service.issue_capability(grantee, cid)
            key2 = await service.access_key(cap2["token"], cid)
            assert key2["key_version"] == 2
            assert base64.b64decode(key2["share_key"]) != raw

            # 授权租户管理员撤销；立即失去权限、旧令牌与密钥失效
            revoked = await service.revoke_contract(grantee, cid, reason="end")
            assert revoked["ok"] is True and revoked["revoked"] is True
            assert revoked["contract"]["status"] == "revoked"
            assert (await service.revoke_contract(grantee, cid))["revoked"] is False
            with pytest.raises(HTTPException) as revoked_key:
                await service.access_key(cap2["token"], cid)
            assert revoked_key.value.status_code in (401, 403)
            assert await perm.can_read_database(grantee.id, db_owner.name) is False
            assert await perm.can_write_database(grantee.id, db_owner.name) is False
            assert seed.db_owner.id not in await accessible_database_ids(db, grantee.id)
            assert (await service.list_contracts(grantee, direction="received"))[0]["status"] == "revoked"

            # 撤销后可重新签 read+write 合同；写权限生效；owner 撤销
            rw = await service.create_contract(
                owner,
                grantee_tenant_id=seed.t_grantee.id,
                resource_id=str(db_owner.id),
                mode="trusted_local_node",
                scopes=["read", "write"],
            )
            await service.accept_contract(grantee, rw["id"])
            assert await perm.can_read_database(grantee.id, db_owner.name) is True
            assert await perm.can_write_database(grantee.id, db_owner.name) is True
            cap_rw = await service.issue_capability(grantee, rw["id"])
            assert set(cap_rw["scopes"]) == {"share:read", "share:write"}
            only_read = await service.issue_capability(grantee, rw["id"], scopes=["read"])
            assert only_read["scopes"] == ["share:read"]
            by_owner = await service.revoke_contract(owner, rw["id"], reason="done")
            assert by_owner["contract"]["status"] == "revoked"
            assert await perm.can_write_database(grantee.id, db_owner.name) is False

    _with_db(run)


def test_e2ee_space_contract_ciphertext_degradation_rotation_and_revoke():
    async def run(factory):
        seed = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, seed.owner.id)
            grantee = await db.get(User, seed.grantee.id)
            grantee_member = await db.get(User, seed.grantee_member.id)
            db_owner = await db.get(Database, seed.db_owner.id)
            service = ShareContractService(db)
            perm = PermissionService(db)

            with pytest.raises(HTTPException) as no_wrap:
                await service.create_contract(
                    owner,
                    grantee_tenant_id=seed.t_grantee.id,
                    resource_id=str(db_owner.id),
                    mode="e2ee_space",
                    scopes=["read"],
                )
            assert no_wrap.value.status_code == 422
            with pytest.raises(HTTPException) as write_denied:
                await service.create_contract(
                    owner,
                    grantee_tenant_id=seed.t_grantee.id,
                    resource_id=str(db_owner.id),
                    mode="e2ee_space",
                    scopes=["read", "write"],
                    wrapped_key="opaque",
                )
            assert write_denied.value.status_code == 422

            contract = await service.create_contract(
                owner,
                grantee_tenant_id=seed.t_grantee.id,
                resource_id=str(db_owner.id),
                mode="e2ee_space",
                scopes=["read"],
                wrapped_key="opaque-envelope-v1",
            )
            cid = contract["id"]
            assert contract["status"] == "pending"
            assert contract["key_wrap_scheme"] == "client_opaque"
            caps = contract["capabilities"]
            assert caps["server_can_decrypt"] is False
            assert caps["server_key_escrow"] is False
            assert caps["standard_kb_access"] is False
            assert caps["synced_plaintext_recallable"] is False
            for item in (
                "no_server_side_rag",
                "no_standard_kb_access",
                "no_write",
                "no_server_key_recovery",
                "no_physical_recall",
            ):
                assert item in contract["degraded"]
                assert item in contract["degraded_reasons"]
            assert "无法物理收回" in contract["recall_notice"]
            assert "opaque-envelope-v1" not in json.dumps(contract)

            # 同一资源可另建 trusted 合同；但 trusted 不能上传密文
            trusted = await service.create_contract(
                owner,
                grantee_tenant_id=seed.t_grantee.id,
                resource_id=str(db_owner.id),
                mode="trusted_local_node",
                scopes=["read"],
            )
            with pytest.raises(HTTPException) as trusted_upload:
                await service.upload_ciphertext(owner, trusted["id"], ciphertext="x")
            assert trusted_upload.value.status_code == 409

            uploaded = await service.upload_ciphertext(
                owner, cid, ciphertext="ENC-V1-OPAQUE-CIPHERTEXT"
            )
            assert uploaded["contract"]["ciphertext"]["uploaded"] is True
            assert uploaded["contract"]["ciphertext"]["version"] == 1
            expected_sha = hashlib.sha256(b"ENC-V1-OPAQUE-CIPHERTEXT").hexdigest()
            assert uploaded["contract"]["ciphertext"]["sha256"] == expected_sha

            with pytest.raises(HTTPException) as pending_cap:
                await service.issue_capability(grantee, cid)
            assert pending_cap.value.status_code == 409

            accepted = await service.accept_contract(grantee, cid)
            assert accepted["status"] == "active"
            # e2ee-space 不进入标准知识库权限/检索/列表
            assert await perm.can_read_database(grantee.id, db_owner.name) is False
            assert seed.db_owner.id not in await accessible_database_ids(db, grantee.id)
            assert (
                await perm.can_access_collection(grantee.id, seed.collection.name) is False
            )

            cap = await service.issue_capability(grantee_member, cid)
            payload = decode_capability_token(cap["token"])
            assert payload["scope"] == ["share:read"]
            assert payload["act"] == [{"type": "share_contract", "id": cid}]
            assert cap["key_version"] == 1
            assert "no_server_side_rag" in cap["degraded"]
            assert "无法物理收回" in cap["recall_notice"]

            key = await service.access_key(cap["token"], cid)
            assert key["mode"] == "e2ee_space"
            assert key["opaque"] is True
            assert key["wrapped_key"] == "opaque-envelope-v1"
            assert "share_key" not in key
            assert "no_physical_recall" in key["degraded"]
            assert key["capabilities"]["server_can_decrypt"] is False
            content = await service.access_content(cap["token"], cid)
            assert content["mode"] == "e2ee_space"
            assert content["ciphertext"] == "ENC-V1-OPAQUE-CIPHERTEXT"
            assert content["ciphertext_sha256"] == expected_sha
            assert content["content_version"] == 1
            assert "no_server_side_rag" in content["degraded"]
            assert "无法物理收回" in content["recall_notice"]
            assert content["synced_plaintext_recallable"] is False

            # 轮换：e2ee 必须提供新不透明包裹；旧令牌失效；新令牌取到新包裹
            with pytest.raises(HTTPException) as no_new_wrap:
                await service.rotate_key(owner, cid)
            assert no_new_wrap.value.status_code == 422
            rotated = await service.rotate_key(
                owner, cid, wrapped_key="opaque-envelope-v2"
            )
            assert rotated["contract"]["key_version"] == 2
            assert rotated["key"]["wrap_scheme"] == "client_opaque"
            assert rotated["recall_notice"]
            with pytest.raises(HTTPException) as old_token:
                await service.access_key(cap["token"], cid)
            assert old_token.value.status_code == 401
            with pytest.raises(HTTPException) as old_token_content:
                await service.access_content(cap["token"], cid)
            assert old_token_content.value.status_code == 401
            cap2 = await service.issue_capability(grantee, cid)
            key2 = await service.access_key(cap2["token"], cid)
            assert key2["key_version"] == 2
            assert key2["wrapped_key"] == "opaque-envelope-v2"
            # 上传新密文版本；新令牌取到 v2，旧客户端即使保留旧值仍无法取新内容
            await service.upload_ciphertext(owner, cid, ciphertext="ENC-V2-OPAQUE-CIPHERTEXT")
            content2 = await service.access_content(cap2["token"], cid)
            assert content2["ciphertext"] == "ENC-V2-OPAQUE-CIPHERTEXT"
            assert content2["content_version"] == 2
            assert content2["ciphertext"] != content["ciphertext"]

            revoked = await service.revoke_contract(owner, cid, reason="done")
            assert revoked["contract"]["status"] == "revoked"
            with pytest.raises(HTTPException) as revoked_key:
                await service.access_key(cap2["token"], cid)
            assert revoked_key.value.status_code in (401, 403)
            with pytest.raises(HTTPException) as revoked_content:
                await service.access_content(cap2["token"], cid)
            assert revoked_content.value.status_code in (401, 403)
            with pytest.raises(HTTPException) as no_new_cap:
                await service.issue_capability(grantee, cid)
            assert no_new_cap.value.status_code == 409
            # 撤销/轮换只阻止后续取数；客户端已取的密文仍留在测试变量里（不可物理收回）
            assert content2["ciphertext"] == "ENC-V2-OPAQUE-CIPHERTEXT"

    _with_db(run)


def test_share_contract_device_binding_expiry_and_tenant_boundaries():
    async def run(factory):
        seed = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, seed.owner.id)
            grantee = await db.get(User, seed.grantee.id)
            grantee_member = await db.get(User, seed.grantee_member.id)
            third = await db.get(User, seed.third.id)
            db_owner = await db.get(Database, seed.db_owner.id)
            service = ShareContractService(db)
            perm = PermissionService(db)

            contract = await service.create_contract(
                owner,
                grantee_tenant_id=seed.t_grantee.id,
                resource_id=str(db_owner.id),
                mode="trusted_local_node",
                scopes=["read"],
            )
            await service.accept_contract(grantee, contract["id"])
            cid = contract["id"]

            # 设备绑定能力令牌：设备吊销/轮换公钥使令牌失效
            device = await DeviceService(db).register(
                grantee_member, name="Grantee Laptop", kind="desktop", public_key=PEM_KEY
            )
            cap = await service.issue_capability(
                grantee_member, cid, device_id=str(device.id)
            )
            await service.access_key(cap["token"], cid)
            await DeviceService(db).rotate_key(grantee_member, str(device.id), JWK_KEY)
            with pytest.raises(HTTPException) as rotated_device:
                await service.access_key(cap["token"], cid)
            assert rotated_device.value.status_code in (401, 403)

            # 合同到期：即使旧能力令牌尚未过期，合同也不再可用；列表显示 expired
            fresh_contract = await service.create_contract(
                owner,
                grantee_tenant_id=seed.t_grantee.id,
                resource_id=str(db_owner.id),
                mode="e2ee_space",
                scopes=["read"],
                wrapped_key="opaque-expiring",
            )
            await service.accept_contract(grantee, fresh_contract["id"])
            cap_exp = await service.issue_capability(grantee, fresh_contract["id"])
            await service.access_key(cap_exp["token"], fresh_contract["id"])
            row = await db.get(ShareContract, uuid.UUID(fresh_contract["id"]))
            row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            await db.commit()
            assert (
                await service.list_contracts(grantee, direction="received")
            )[0]["status"] == "expired"
            with pytest.raises(HTTPException) as expired_token:
                await service.access_key(cap_exp["token"], fresh_contract["id"])
            assert expired_token.value.status_code in (401, 403)
            with pytest.raises(HTTPException) as expired_cap:
                await service.issue_capability(grantee, fresh_contract["id"])
            assert expired_cap.value.status_code == 409
            with pytest.raises(HTTPException) as expired_rotate:
                await service.rotate_key(
                    owner, fresh_contract["id"], wrapped_key="opaque-next"
                )
            assert expired_rotate.value.status_code == 409

            # 把原 trusted 合同也置为过期，权限立即失效
            row2 = await db.get(ShareContract, uuid.UUID(cid))
            row2.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            await db.commit()
            assert await perm.can_read_database(grantee.id, db_owner.name) is False
            assert seed.db_owner.id not in await accessible_database_ids(db, grantee.id)
            with pytest.raises(HTTPException) as expired_key:
                await service.access_key(cap_exp["token"], fresh_contract["id"])
            assert expired_key.value.status_code in (401, 403)

            # 非合同参与租户不能读/接受/撤销/轮换/签令牌
            pending = await service.create_contract(
                owner,
                grantee_tenant_id=seed.t_grantee.id,
                resource_id=str(db_owner.id),
                mode="trusted_local_node",
                scopes=["read", "write"],
            )
            for call, status_code in (
                (lambda: service.accept_contract(third, pending["id"]), 404),
                (lambda: service.reject_contract(third, pending["id"]), 404),
                (lambda: service.revoke_contract(third, pending["id"]), 404),
                (lambda: service.rotate_key(third, pending["id"]), 404),
                (lambda: service.issue_capability(third, pending["id"]), 404),
            ):
                with pytest.raises(HTTPException) as denied:
                    await call()
                assert denied.value.status_code == status_code
            # 目标租户拒绝后不可再接受
            rejected = await service.reject_contract(grantee, pending["id"])
            assert rejected["status"] == "rejected"
            with pytest.raises(HTTPException) as rejected_accept:
                await service.accept_contract(grantee, pending["id"])
            assert rejected_accept.value.status_code == 409
            with pytest.raises(HTTPException) as rejected_revoke:
                await service.revoke_contract(grantee, pending["id"])
            assert rejected_revoke.value.status_code == 409

    _with_db(run)


def test_share_contract_wrong_resource_and_cross_contract_token():
    async def run(factory):
        seed = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, seed.owner.id)
            grantee = await db.get(User, seed.grantee.id)
            service = ShareContractService(db)
            with pytest.raises(HTTPException) as wrong_resource:
                await service.create_contract(
                    owner,
                    grantee_tenant_id=seed.t_grantee.id,
                    resource_id=str(seed.db_grantee.id),
                    mode="trusted_local_node",
                    scopes=["read"],
                )
            assert wrong_resource.value.status_code == 404

            # 同一 owner/grantee 若允许共享两个不同的 owner 库，令牌仅对合同自身有效
            db2 = Database(
                name=f"kb-owner2-{uuid.uuid4().hex[:8]}",
                description="owner kb 2",
                tenant_id=seed.t_owner.id,
                is_active=True,
            )
            db.add(db2)
            await db.commit()
            await db.refresh(db2)
            c1 = await service.create_contract(
                owner,
                grantee_tenant_id=seed.t_grantee.id,
                resource_id=str(seed.db_owner.id),
                mode="trusted_local_node",
                scopes=["read"],
            )
            c2 = await service.create_contract(
                owner,
                grantee_tenant_id=seed.t_grantee.id,
                resource_id=str(db2.id),
                mode="trusted_local_node",
                scopes=["read"],
            )
            await service.accept_contract(grantee, c1["id"])
            await service.accept_contract(grantee, c2["id"])
            cap1 = await service.issue_capability(grantee, c1["id"])
            k1 = await service.access_key(cap1["token"], c1["id"])
            assert k1["key_version"] == 1
            with pytest.raises(HTTPException) as mismatch:
                await service.access_key(cap1["token"], c2["id"])
            assert mismatch.value.status_code == 403
            with pytest.raises(HTTPException) as content_mismatch:
                await service.access_content(cap1["token"], c2["id"])
            assert content_mismatch.value.status_code in (401, 403, 409)

    _with_db(run)


def test_share_http_api_end_to_end_and_routes():
    schema = f"test_share_api_{uuid.uuid4().hex[:8]}"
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
                    owner_h = {"Authorization": f"Bearer {_token(seed.owner.id)}"}
                    grantee_h = {"Authorization": f"Bearer {_token(seed.grantee.id)}"}
                    third_h = {"Authorization": f"Bearer {_token(seed.third.id)}"}

                    # 未登录 401
                    assert (await client.get("/api/share/contracts")).status_code == 401

                    create = await client.post(
                        "/api/share/contracts",
                        headers=owner_h,
                        json={
                            "grantee_tenant_id": seed.t_grantee.id,
                            "resource_type": "database",
                            "resource_id": str(seed.db_owner.id),
                            "mode": "e2ee_space",
                            "scopes": ["read"],
                            "wrapped_key": "http-opaque-v1",
                        },
                    )
                    assert create.status_code == 200
                    contract = create.json()["data"]
                    cid = contract["id"]
                    assert contract["status"] == "pending"
                    assert contract["mode"] == "e2ee_space"
                    assert contract["capabilities"]["server_can_decrypt"] is False
                    assert "no_physical_recall" in contract["degraded"]
                    assert "无法物理收回" in contract["recall_notice"]

                    listed = await client.get(
                        "/api/share/contracts?direction=received", headers=grantee_h
                    )
                    assert listed.status_code == 200
                    assert listed.json()["data"][0]["id"] == cid
                    assert (
                        await client.get("/api/share/contracts", headers=third_h)
                    ).json()["data"] == []

                    accepted = await client.post(
                        f"/api/share/contracts/{cid}/accept", headers=grantee_h
                    )
                    assert accepted.status_code == 200
                    assert accepted.json()["data"]["status"] == "active"

                    uploaded = await client.put(
                        f"/api/share/contracts/{cid}/ciphertext",
                        headers=owner_h,
                        json={"ciphertext": "HTTP-CIPHER-V1"},
                    )
                    assert uploaded.status_code == 200
                    assert uploaded.json()["data"]["contract"]["ciphertext"][
                        "version"
                    ] == 1

                    cap_resp = await client.post(
                        f"/api/share/contracts/{cid}/capabilities",
                        headers=grantee_h,
                        json={"ttl_seconds": 600},
                    )
                    assert cap_resp.status_code == 200
                    cap_data = cap_resp.json()["data"]
                    token = cap_data["token"]
                    assert token.startswith("cap_")
                    assert cap_data["scopes"] == ["share:read"]

                    # capability 令牌不能当用户 JWT 用
                    assert (
                        await client.get(
                            "/api/share/contracts",
                            headers={"Authorization": f"Bearer {token}"},
                        )
                    ).status_code == 401

                    cap_headers = {"Authorization": f"Bearer {token}"}
                    key_resp = await client.get(
                        f"/api/share/access/contracts/{cid}/key", headers=cap_headers
                    )
                    assert key_resp.status_code == 200
                    key_data = key_resp.json()["data"]
                    assert key_data["opaque"] is True
                    assert key_data["wrapped_key"] == "http-opaque-v1"
                    assert "share_key" not in key_data
                    content_resp = await client.get(
                        f"/api/share/access/contracts/{cid}/content",
                        headers=cap_headers,
                    )
                    assert content_resp.status_code == 200
                    assert content_resp.json()["data"]["ciphertext"] == "HTTP-CIPHER-V1"
                    assert (
                        await client.get(
                            f"/api/share/access/contracts/{cid}/key", headers=grantee_h
                        )
                    ).status_code == 401
                    assert (
                        await client.get(f"/api/share/access/contracts/{cid}/key")
                    ).status_code == 401

                    # 轮换与撤销经 HTTP 生效
                    no_wrap_rotate = await client.post(
                        f"/api/share/contracts/{cid}/keys/rotate", headers=owner_h
                    )
                    assert no_wrap_rotate.status_code == 422
                    rotated = await client.post(
                        f"/api/share/contracts/{cid}/keys/rotate",
                        headers=owner_h,
                        json={"wrapped_key": "http-opaque-v2"},
                    )
                    assert rotated.status_code == 200
                    assert rotated.json()["data"]["contract"]["key_version"] == 2
                    assert (
                        await client.get(
                            f"/api/share/access/contracts/{cid}/key", headers=cap_headers
                        )
                    ).status_code == 401
                    cap2 = await client.post(
                        f"/api/share/contracts/{cid}/capabilities",
                        headers=grantee_h,
                    )
                    assert cap2.status_code == 200
                    cap2_headers = {
                        "Authorization": f"Bearer {cap2.json()['data']['token']}"
                    }
                    key2 = await client.get(
                        f"/api/share/access/contracts/{cid}/key", headers=cap2_headers
                    )
                    assert key2.status_code == 200
                    assert key2.json()["data"]["wrapped_key"] == "http-opaque-v2"

                    revoked = await client.post(
                        f"/api/share/contracts/{cid}/revoke",
                        headers=grantee_h,
                        json={"reason": "done"},
                    )
                    assert revoked.status_code == 200
                    assert revoked.json()["data"]["contract"]["status"] == "revoked"
                    assert (
                        await client.get(
                            f"/api/share/access/contracts/{cid}/content",
                            headers=cap2_headers,
                        )
                    ).status_code in (401, 403)

                    # trusted 合同走 HTTP 创建/接受并授予库权限
                    trusted_resp = await client.post(
                        "/api/share/contracts",
                        headers=owner_h,
                        json={
                            "grantee_tenant_id": seed.t_grantee.id,
                            "resource_type": "database",
                            "resource_id": str(seed.db_owner.id),
                            "mode": "trusted_local_node",
                            "scopes": ["read"],
                        },
                    )
                    assert trusted_resp.status_code == 200
                    trusted = trusted_resp.json()["data"]
                    assert trusted["mode"] == "trusted_local_node"
                    assert trusted["capabilities"]["server_can_decrypt"] is True
                    accept_trusted = await client.post(
                        f"/api/share/contracts/{trusted['id']}/accept",
                        headers=grantee_h,
                    )
                    assert accept_trusted.status_code == 200
                    # grantee 活动租户现在能在知识库列表看到共享库，且只读
                    db_list = await client.get(
                        "/api/relation/database/all", headers=grantee_h
                    )
                    assert db_list.status_code == 200
                    rows = db_list.json()["data"]
                    shared_row = next(
                        row for row in rows if row["id"] == seed.db_owner.id
                    )
                    assert shared_row["can_write"] is False
                    assert shared_row["can_manage"] is False
                    # 目标租户普通成员不能接受/发令牌；owner 侧也不能签
                    assert (
                        await client.post(
                            f"/api/share/contracts/{trusted['id']}/accept",
                            headers={
                                "Authorization": f"Bearer {_token(seed.grantee_member.id)}"
                            },
                        )
                    ).status_code == 403
                    assert (
                        await client.post(
                            f"/api/share/contracts/{trusted['id']}/capabilities",
                            headers=owner_h,
                        )
                    ).status_code == 403
            finally:
                app.dependency_overrides.pop(get_relation_db, None)
        finally:
            await engine.dispose()
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin.dispose()

    asyncio.run(run())


def test_share_routes_registered():
    paths = app.openapi()["paths"]
    assert "post" in paths["/api/share/contracts"]
    assert "get" in paths["/api/share/contracts"]
    assert "post" in paths["/api/share/contracts/{contract_id}/accept"]
    assert "post" in paths["/api/share/contracts/{contract_id}/capabilities"]
    assert "post" in paths["/api/share/contracts/{contract_id}/keys/rotate"]
    assert "get" in paths["/api/share/access/contracts/{contract_id}/key"]
    assert "get" in paths["/api/share/access/contracts/{contract_id}/content"]
