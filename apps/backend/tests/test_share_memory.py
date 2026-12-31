"""跨实例记忆共享合同：只读快照、显式受众限定与信任门禁测试。"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import HTTPException
from jose import jwt
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from main import app
from src.client import get_relation_db
from src.config import algorithm, postgre_addr, secret_key
from src.models import (
    Base,
    PersonalMemoryItem,
    PluginAudit,
    Role,
    Tenant,
    TenantMember,
    User,
)
from src.personal.projection import MemoryProjection
from src.share.service import ShareContractService


def _with_db(callback):
    schema = f"test_share_memory_{uuid.uuid4().hex[:8]}"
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


async def _make_actor(db, tag: str, *, role_id: int = 1, team: bool = False):
    tenant = Tenant(
        name=f"{tag}-{uuid.uuid4().hex[:6]}", mode="team" if team else "personal"
    )
    db.add(tenant)
    await db.flush()
    user = User(
        name=f"{tag}-{uuid.uuid4().hex[:6]}",
        password="x",
        role_id=role_id,
        is_active=True,
        token_version=0,
        personal_tenant_id=None if team else tenant.id,
        tenant_id=tenant.id,
    )
    db.add(user)
    await db.flush()
    db.add(TenantMember(tenant_id=tenant.id, user_id=user.id, role="owner"))
    await db.flush()
    return user, tenant


async def _seed_memory(factory):
    async with factory() as db:
        db.add(Role(id=1, name="user"))
        await db.flush()
        owner, t_owner = await _make_actor(db, "owner")
        grantee, t_grantee = await _make_actor(db, "grantee")
        third, t_third = await _make_actor(db, "third")
        team_user, t_team = await _make_actor(db, "team", team=True)
        projection = MemoryProjection(db)

        def msg(sid: str, quote: str):
            return [{"source_kind": "message", "source_id": sid, "quote": quote}]

        m1 = await projection.remember(
            t_owner.id,
            actor="owner",
            memory_type="preference",
            text="我喜欢乌龙茶",
            evidence=msg("msg:1", "我喜欢乌龙茶"),
        )
        m2 = await projection.remember(
            t_owner.id,
            actor="owner",
            memory_type="preference",
            text="我的常用编辑器是 Neovim",
            evidence=msg("msg:2", "常用编辑器是 Neovim"),
        )
        caution = await projection.create_item(
            t_owner.id,
            actor="owner",
            memory_type="fact",
            text="我下午通常喝茶",
            evidence=msg("msg:3", "下午喝茶"),
            origin="inferred",
            status="active",
            review_status="auto_accepted",
            auto_accept_hours=None,
        )
        untrusted = await projection.create_item(
            t_owner.id,
            actor="owner",
            memory_type="fact",
            text="网上搜索到的外部说法",
            evidence=[{"source_kind": "web", "source_id": "web:1", "quote": "网上说法"}],
            origin="inferred",
            status="active",
            review_status="auto_accepted",
            auto_accept_hours=None,
        )
        candidate = await projection.create_item(
            t_owner.id,
            actor="owner",
            memory_type="preference",
            text="候选偏好还不应该共享",
            evidence=msg("msg:4", "候选偏好"),
            origin="user_stated",
            status="candidate",
            review_status="pending",
            auto_accept_hours=None,
        )
        relationship = await projection.remember(
            t_owner.id,
            actor="owner",
            memory_type="relationship",
            space="relationship:amy",
            text="和 Amy 的专属关系记忆",
            evidence=msg("msg:5", "关系记忆"),
        )
        expired = await projection.create_item(
            t_owner.id,
            actor="owner",
            memory_type="fact",
            text="已经过期的事实",
            evidence=msg("msg:6", "过期事实"),
            origin="user_stated",
            status="active",
            review_status="confirmed",
            valid_until=datetime.now(timezone.utc) - timedelta(days=1),
            auto_accept_hours=None,
        )
        await db.commit()
        return {
            "owner": owner,
            "grantee": grantee,
            "third": third,
            "team_user": team_user,
            "t_owner": t_owner,
            "t_grantee": t_grantee,
            "t_third": t_third,
            "t_team": t_team,
            "m1": m1.id,
            "m2": m2.id,
            "caution": caution.id,
            "untrusted": untrusted.id,
            "candidate": candidate.id,
            "relationship": relationship.id,
            "expired": expired.id,
        }


def test_memory_contract_selected_and_all_trusted_user_core():
    async def run(factory):
        seed = await _seed_memory(factory)
        async with factory() as db:
            owner = await db.get(User, seed["owner"].id)
            grantee = await db.get(User, seed["grantee"].id)
            service = ShareContractService(db)
            base = {
                "grantee_tenant_id": seed["t_grantee"].id,
                "resource_type": "memory",
                "resource_id": str(seed["t_owner"].id),
                "mode": "trusted_local_node",
                "scopes": ["read"],
            }
            # invalid modes/scopes/resource/eligibility
            for overrides, expected in [
                ({"mode": "e2ee_space", "wrapped_key": "opaque"}, 422),
                ({"scopes": ["read", "write"]}, 422),
                ({"scopes": ["write"]}, 422),
                ({"resource_id": str(seed["t_grantee"].id)}, 422),
                ({"resource_id": "not-a-tenant"}, 422),
                ({"meta": {"memory_ids": [seed["caution"]]}}, 422),
                ({"meta": {"memory_ids": [seed["untrusted"]]}}, 422),
                ({"meta": {"memory_ids": [seed["candidate"]]}}, 422),
                ({"meta": {"memory_ids": [seed["relationship"]]}}, 422),
                ({"meta": {"memory_ids": [seed["expired"]]}}, 422),
                ({"meta": {"memory_ids": ["mem-missing"]}}, 422),
                ({"meta": {"memory_ids": []}}, 422),
            ]:
                with pytest.raises(HTTPException) as invalid:
                    await service.create_contract(owner, **{**base, **overrides})
                assert invalid.value.status_code == expected, overrides
            team_owner = await db.get(User, seed["team_user"].id)
            with pytest.raises(HTTPException) as team:
                await service.create_contract(
                    team_owner,
                    grantee_tenant_id=seed["t_grantee"].id,
                    resource_type="memory",
                    resource_id=str(seed["t_team"].id),
                    mode="trusted_local_node",
                    scopes=["read"],
                )
            assert team.value.status_code == 422

            # selected memory contract
            selected = await service.create_contract(
                owner, **{**base, "meta": {"memory_ids": [seed["m1"]]}}
            )
            assert selected["resource_type"] == "memory"
            assert selected["meta"]["memory_scope"] == "selected"
            assert selected["meta"]["memory_ids"] == [seed["m1"]]
            cid = selected["id"]
            await service.accept_contract(grantee, cid)
            cap = await service.issue_capability(grantee, cid)
            result = await service.access_memory(cap["token"], cid)
            assert result["resource_type"] == "memory"
            assert result["memory"]["scope"] == "selected"
            assert result["memory"]["count"] == 1
            assert result["memory"]["truncated"] is False
            item = result["memory"]["items"][0]
            assert item["id"] == seed["m1"]
            assert item["text"] == "我喜欢乌龙茶"
            assert set(item) == {
                "id",
                "memory_type",
                "text",
                "summary",
                "space",
                "pinned",
                "certified",
                "updated_at",
            }
            assert item["space"] == "user_core"
            assert result["capabilities"]["max_scopes"] == ["read", "write"]

            # normal JWT / missing token cannot use access endpoint (service verify)
            with pytest.raises(HTTPException):
                await service.access_memory(None, cid)
            assert (
                await db.scalar(
                    select(PluginAudit.id).where(
                        PluginAudit.profile == "share",
                        PluginAudit.action == "memory_read",
                        PluginAudit.target == cid,
                    )
                )
            ) is not None

            real_grantee = await db.get(User, seed["grantee"].id)
            await service.revoke_contract(
                owner, cid, reason="done"
            )
            with pytest.raises(HTTPException) as revoked:
                await service.access_memory(cap["token"], cid)
            assert revoked.value.status_code in (401, 403)

            # all active trusted user_core memories (excludes caution/untrusted/candidate/relationship/expired)
            all_contract = await service.create_contract(owner, **base)
            assert all_contract["meta"]["memory_scope"] == "all_user_core"
            assert all_contract["meta"]["memory_ids"] == []
            cid2 = all_contract["id"]
            await service.accept_contract(real_grantee, cid2)
            cap2 = await service.issue_capability(real_grantee, cid2)
            all_result = await service.access_memory(cap2["token"], cid2)
            ids = {i["id"] for i in all_result["memory"]["items"]}
            assert ids == {seed["m1"], seed["m2"]}
            assert seed["caution"] not in ids
            assert seed["untrusted"] not in ids
            assert seed["candidate"] not in ids
            assert seed["relationship"] not in ids
            assert seed["expired"] not in ids

            # ineligible->access denied after deletion (past-valid row etc) not needed; wrong resource contract 409
            with pytest.raises(HTTPException) as wrong:
                await service.access_project(cap2["token"], cid2)
            assert wrong.value.status_code == 409

    _with_db(run)


def test_memory_share_http_access_and_revoke():
    async def run(factory):
        seed = await _seed_memory(factory)

        async def override_db():
            async with factory() as db:
                yield db

        app.dependency_overrides[get_relation_db] = override_db
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                owner_h = {"Authorization": f"Bearer {_token(seed['owner'].id)}"}
                grantee_h = {"Authorization": f"Bearer {_token(seed['grantee'].id)}"}
                created = await client.post(
                    "/api/share/contracts",
                    headers=owner_h,
                    json={
                        "grantee_tenant_id": seed["t_grantee"].id,
                        "resource_type": "memory",
                        "resource_id": str(seed["t_owner"].id),
                        "mode": "trusted_local_node",
                        "scopes": ["read"],
                        "meta": {"memory_ids": [seed["m1"]]},
                    },
                )
                assert created.status_code == 200, created.text
                cid = created.json()["data"]["id"]
                bad = await client.post(
                    "/api/share/contracts",
                    headers=owner_h,
                    json={
                        "grantee_tenant_id": seed["t_grantee"].id,
                        "resource_type": "memory",
                        "resource_id": str(seed["t_owner"].id),
                        "scopes": ["read"],
                        "meta": {"memory_ids": [seed["untrusted"]]},
                    },
                )
                assert bad.status_code == 422
                accepted = await client.post(
                    f"/api/share/contracts/{cid}/accept", headers=grantee_h
                )
                assert accepted.status_code == 200
                cap = await client.post(
                    f"/api/share/contracts/{cid}/capabilities", headers=grantee_h
                )
                assert cap.status_code == 200
                cap_h = {"Authorization": f"Bearer {cap.json()['data']['token']}"}
                accessed = await client.get(
                    f"/api/share/access/contracts/{cid}/memory", headers=cap_h
                )
                assert accessed.status_code == 200, accessed.text
                data = accessed.json()["data"]
                assert data["resource_type"] == "memory"
                assert [i["id"] for i in data["memory"]["items"]] == [seed["m1"]]
                assert (
                    await client.get(
                        f"/api/share/access/contracts/{cid}/memory",
                        headers=grantee_h,
                    )
                ).status_code == 401
                revoked = await client.post(
                    f"/api/share/contracts/{cid}/revoke",
                    headers=owner_h,
                    json={"reason": "http done"},
                )
                assert revoked.status_code == 200
                after = await client.get(
                    f"/api/share/access/contracts/{cid}/memory", headers=cap_h
                )
                assert after.status_code in (401, 403)
                paths = (await client.get("/openapi.json")).json()["paths"]
                assert "/api/share/access/contracts/{contract_id}/memory" in paths
        finally:
            app.dependency_overrides.pop(get_relation_db, None)

    _with_db(run)


def _token(user_id: int, tv: int = 0) -> str:
    return jwt.encode({"sub": str(user_id), "tv": int(tv)}, secret_key, algorithm=algorithm)
