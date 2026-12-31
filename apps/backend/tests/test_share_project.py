"""PAOS Wave 3D：ShareContract 项目黑板（project）只读共享与能力令牌访问测试。"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone

import httpx
import pytest
from fastapi import HTTPException
from jose import jwt
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from main import app
from src.client import get_relation_db
from src.config import algorithm, postgre_addr, secret_key
from src.models import (
    Base,
    BuildWorkspace,
    Database,
    PaProjectState,
    Role,
    ShareContract,
    Tenant,
    TenantMember,
    User,
)
from src.share.service import ShareContractService


def _with_db(callback):
    schema = f"test_share_project_{uuid.uuid4().hex[:8]}"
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


def _project_state() -> dict:
    long_text = "决策内容" * 120
    return {
        "schema_version": 1,
        "focus": "完成项目黑板共享",
        "brief": "Apollo 项目的共享说明",
        "decisions": [
            {"log_id": i, "text": long_text if i == 10 else f"决策 {i}", "actor": "user", "created_at": "2026-12-29T00:00:00+00:00", "source": {"run_id": f"r{i}"}}
            for i in range(1, 11)
        ],
        "constraints": [
            {"log_id": 21, "text": "不泄露绝对路径", "actor": "user", "created_at": "2026-12-29T00:00:00+00:00"}
        ],
        "open_loops": [
            {"log_id": 31, "text": "待评估写入共享", "actor": "user", "created_at": "2026-12-29T00:00:00+00:00"}
        ],
        "next_steps": [
            {"log_id": 41, "text": "补齐浏览器冒烟", "actor": "user", "created_at": "2026-12-29T00:00:00+00:00"}
        ],
        "notes": [
            {"log_id": 51, "text": "项目备注", "actor": "user", "created_at": "2026-12-29T00:00:00+00:00"}
        ],
        "recent_changes": [
            {
                "log_id": 61,
                "summary": "补充共享合同",
                "changed_files": [
                    "out/report.md",
                    "/Users/secret/root/file.txt",
                    "../escape.txt",
                ],
                "at": "2026-12-29T00:00:00+00:00",
            }
        ],
        "candidates": [
            {"log_id": 71, "text": "候选内容不应泄露", "status": "candidate"}
        ],
    }


async def _make_actor(db, tag: str, *, role_id: int):
    tenant = Tenant(name=f"{tag}-{uuid.uuid4().hex[:6]}", mode="personal")
    db.add(tenant)
    await db.flush()
    user = User(
        name=f"{tag}-{uuid.uuid4().hex[:6]}",
        password="x",
        role_id=role_id,
        is_active=True,
        token_version=0,
        personal_tenant_id=tenant.id,
        tenant_id=tenant.id,
    )
    db.add(user)
    await db.flush()
    db.add(TenantMember(tenant_id=tenant.id, user_id=user.id, role="owner"))
    await db.flush()
    return user, tenant


async def _make_workspace(
    db,
    owner: User,
    tenant: Tenant,
    *,
    name: str,
    slug: str,
    state: dict | None = None,
    revision: int = 1,
) -> BuildWorkspace:
    workspace = BuildWorkspace(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        user_id=owner.id,
        name=name,
        path=f"/tmp/nonexistent-{uuid.uuid4().hex}",
        root_path=f"/tmp/nonexistent-{uuid.uuid4().hex}",
        slug=slug,
        capabilities={},
        meta={"managed": True},
    )
    db.add(workspace)
    await db.flush()
    if state is not None:
        db.add(
            PaProjectState(
                workspace_id=workspace.id,
                user_id=owner.id,
                tenant_id=tenant.id,
                revision=revision,
                state=state,
            )
        )
        await db.flush()
    return workspace


async def _seed_project(factory):
    async with factory() as db:
        db.add(Role(id=1, name="user"))
        await db.flush()
        owner, t_owner = await _make_actor(db, "owner", role_id=1)
        grantee, t_grantee = await _make_actor(db, "grantee", role_id=1)
        third, t_third = await _make_actor(db, "third", role_id=1)
        ws_main = await _make_workspace(
            db,
            owner,
            t_owner,
            name="Apollo 项目",
            slug="apollo-main",
            state=_project_state(),
            revision=7,
        )
        ws_second = await _make_workspace(
            db,
            owner,
            t_owner,
            name="Borealis 项目",
            slug="borealis",
            state={"focus": "第二项目", "decisions": []},
            revision=2,
        )
        ws_archived = await _make_workspace(
            db,
            owner,
            t_owner,
            name="归档项目",
            slug="archived",
        )
        ws_archived.archived_at = datetime.now(timezone.utc)
        ws_third = await _make_workspace(
            db,
            third,
            t_third,
            name="第三方项目",
            slug="third",
        )
        db.add(
            Database(
                name=f"kb-{uuid.uuid4().hex[:6]}",
                description="owner",
                tenant_id=t_owner.id,
                is_active=True,
            )
        )
        await db.commit()
        await db.refresh(owner)
        await db.refresh(grantee)
        await db.refresh(third)
        return {
            "owner": owner,
            "grantee": grantee,
            "third": third,
            "t_owner": t_owner,
            "t_grantee": t_grantee,
            "t_third": t_third,
            "ws_main": ws_main,
            "ws_second": ws_second,
            "ws_archived": ws_archived,
            "ws_third": ws_third,
        }


def _token(user_id: int, tv: int = 0) -> str:
    return jwt.encode(
        {"sub": str(user_id), "tv": int(tv)}, secret_key, algorithm=algorithm
    )


def test_project_contract_lifecycle_access_and_security():
    async def run(factory):
        seed = await _seed_project(factory)
        async with factory() as db:
            owner = await db.get(User, seed["owner"].id)
            grantee = await db.get(User, seed["grantee"].id)
            service = ShareContractService(db)
            ws_main = await db.get(BuildWorkspace, seed["ws_main"].id)
            ws_main_id = str(ws_main.id)
            grantee_tid = seed["t_grantee"].id

            base = {
                "grantee_tenant_id": grantee_tid,
                "resource_type": "project",
                "resource_id": ws_main_id,
                "mode": "trusted_local_node",
                "scopes": ["read"],
            }
            for kwargs, expected in [
                ({"mode": "weird"}, 422),
                ({"scopes": ["read", "bogus"]}, 422),
                ({"resource_id": "not-a-uuid"}, 422),
                ({"resource_id": str(uuid.uuid4())}, 404),
                ({"resource_id": str(seed["ws_archived"].id)}, 409),
                ({"resource_id": str(seed["ws_third"].id)}, 404),
            ]:
                payload = {**base, **kwargs}
                with pytest.raises(HTTPException) as err:
                    await service.create_contract(owner, **payload)
                assert err.value.status_code == expected, (kwargs, err.value.detail)

            contract = await service.create_contract(owner, **base)
            assert contract["resource_type"] == "project"
            assert contract["resource_id"] == ws_main_id
            assert contract["status"] == "pending"
            assert contract["mode"] == "trusted_local_node"
            assert contract["scopes"] == ["read"]
            assert contract["meta"]["project_name"] == "Apollo 项目"
            assert contract["meta"]["project_slug"] == "apollo-main"
            assert contract["meta"]["workspace_id"] == ws_main_id

            with pytest.raises(HTTPException) as dup:
                await service.create_contract(owner, **base)
            assert dup.value.status_code == 409

            with pytest.raises(HTTPException) as pending_cap:
                await service.issue_capability(grantee, contract["id"])
            assert pending_cap.value.status_code == 409

            accepted = await service.accept_contract(grantee, contract["id"])
            assert accepted["status"] == "active"

            contract2 = await service.create_contract(
                owner,
                grantee_tenant_id=grantee_tid,
                resource_type="project",
                resource_id=str(seed["ws_second"].id),
                mode="trusted_local_node",
                scopes=["read"],
            )
            await service.accept_contract(grantee, contract2["id"])
            cap = await service.issue_capability(grantee, contract["id"])

            result = await service.access_project(cap["token"], contract["id"])
            assert result["contract_id"] == contract["id"]
            assert result["resource_type"] == "project"
            assert result["project"]["id"] == ws_main_id
            assert result["project"]["name"] == "Apollo 项目"
            assert result["project"]["slug"] == "apollo-main"
            assert result["project"]["revision"] == 7
            assert result["project"]["updated_at"] is not None
            assert result["brief"]["revision"] == 7
            assert "<project_state version=\"7\">" in result["brief"]["text"]
            assert "项目焦点：完成项目黑板共享" in result["brief"]["text"]
            assert "已确认决策" in result["brief"]["text"]
            assert isinstance(result["brief"]["truncated"], bool)
            assert result["mode"] == "trusted_local_node"
            assert result["scopes"] == ["read"]
            assert "capabilities" in result and "notice" in result

            state = result["state"]
            assert state["focus"] == "完成项目黑板共享"
            assert state["brief"] == "Apollo 项目的共享说明"
            assert len(state["decisions"]) == 8
            assert state["decisions"][0]["text"] == "决策 3"
            assert len(state["decisions"][-1]["text"]) == 300
            assert "source" not in state["decisions"][-1]
            assert state["constraints"][0]["text"] == "不泄露绝对路径"
            assert state["open_loops"][0]["text"] == "待评估写入共享"
            assert state["next_steps"][0]["text"] == "补齐浏览器冒烟"
            assert state["notes"][0]["text"] == "项目备注"
            assert "candidates" not in state
            assert state["recent_changes"][0]["summary"] == "补充共享合同"
            assert state["recent_changes"][0]["changed_files"] == ["out/report.md"]
            dumped = json.dumps(result, ensure_ascii=False)
            assert "候选内容不应泄露" not in dumped
            assert "/Users/secret" not in dumped
            assert str(ws_main.path) not in dumped

            # cross-contract capability token is rejected
            with pytest.raises(HTTPException) as cross:
                await service.access_project(cap["token"], contract2["id"])
            assert cross.value.status_code == 403

            # database contract token cannot read project endpoint
            from sqlalchemy import select

            from src.models import Database

            db_row = (await db.execute(select(Database))).scalars().first()
            db_contract = await service.create_contract(
                owner,
                grantee_tenant_id=grantee_tid,
                resource_type="database",
                resource_id=str(db_row.id),
                mode="trusted_local_node",
                scopes=["read"],
            )
            await service.accept_contract(grantee, db_contract["id"])
            db_cap = await service.issue_capability(grantee, db_contract["id"])
            with pytest.raises(HTTPException) as wrong_type:
                await service.access_project(db_cap["token"], db_contract["id"])
            assert wrong_type.value.status_code == 409

            # revoked contract blocks immediately
            await service.revoke_contract(grantee, contract["id"], reason="done")
            with pytest.raises(HTTPException) as revoked:
                await service.access_project(cap["token"], contract["id"])
            assert revoked.value.status_code in (401, 403)

            # rotation invalidates old token; archive/deletion returns 404
            contract3 = await service.create_contract(owner, **base)
            await service.accept_contract(grantee, contract3["id"])
            cap3 = await service.issue_capability(grantee, contract3["id"])
            await service.rotate_key(owner, contract3["id"])
            with pytest.raises(HTTPException) as stale:
                await service.access_project(cap3["token"], contract3["id"])
            assert stale.value.status_code in (401, 403)
            cap4 = await service.issue_capability(grantee, contract3["id"])
            ws_main.archived_at = datetime.now(timezone.utc)
            await db.commit()
            with pytest.raises(HTTPException) as archived:
                await service.access_project(cap4["token"], contract3["id"])
            assert archived.value.status_code == 404
            with pytest.raises(HTTPException) as archived_cap:
                await service.issue_capability(grantee, contract3["id"])
            assert archived_cap.value.status_code == 404
            ws_main.archived_at = None
            await db.commit()
            await db.delete(ws_main)
            await db.commit()
            with pytest.raises(HTTPException) as deleted:
                await service.access_project(cap4["token"], contract3["id"])
            assert deleted.value.status_code == 404

            audits = (
                await db.execute(
                    text("select action from plugin_audit where target = :cid"),
                    {"cid": contract["id"]},
                )
            ).scalars().all()
            assert {
                "create",
                "accept",
                "capability_issue",
                "project_read",
                "revoke",
            } <= set(audits)

    _with_db(run)


def test_project_share_http_api_end_to_end_and_routes():
    schema = f"test_share_project_api_{uuid.uuid4().hex[:8]}"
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
            seed = await _seed_project(factory)
            app.dependency_overrides[get_relation_db] = override_db
            transport = httpx.ASGITransport(app=app)
            try:
                async with httpx.AsyncClient(
                    transport=transport, base_url="http://test"
                ) as client:
                    owner_h = {"Authorization": f"Bearer {_token(seed['owner'].id)}"}
                    grantee_h = {
                        "Authorization": f"Bearer {_token(seed['grantee'].id)}"
                    }
                    create = await client.post(
                        "/api/share/contracts",
                        headers=owner_h,
                        json={
                            "grantee_tenant_id": seed["t_grantee"].id,
                            "resource_type": "project",
                            "resource_id": str(seed["ws_main"].id),
                            "mode": "trusted_local_node",
                            "scopes": ["read"],
                        },
                    )
                    assert create.status_code == 200, create.text
                    contract = create.json()["data"]
                    cid = contract["id"]
                    assert contract["resource_type"] == "project"
                    assert contract["meta"]["project_name"] == "Apollo 项目"

                    invalid = await client.post(
                        "/api/share/contracts",
                        headers=owner_h,
                        json={
                            "grantee_tenant_id": seed["t_grantee"].id,
                            "resource_type": "project",
                            "resource_id": str(seed["ws_second"].id),
                            "mode": "weird",
                            "scopes": ["read"],
                        },
                    )
                    assert invalid.status_code == 422

                    accept = await client.post(
                        f"/api/share/contracts/{cid}/accept", headers=grantee_h
                    )
                    assert accept.status_code == 200
                    assert accept.json()["data"]["status"] == "active"
                    cap_resp = await client.post(
                        f"/api/share/contracts/{cid}/capabilities", headers=grantee_h
                    )
                    assert cap_resp.status_code == 200
                    token = cap_resp.json()["data"]["token"]
                    cap_h = {"Authorization": f"Bearer {token}"}

                    project_resp = await client.get(
                        f"/api/share/access/contracts/{cid}/project", headers=cap_h
                    )
                    assert project_resp.status_code == 200, project_resp.text
                    payload = project_resp.json()["data"]
                    assert payload["project"]["name"] == "Apollo 项目"
                    assert payload["state"]["focus"] == "完成项目黑板共享"
                    assert payload["brief"]["text"]

                    # capability token route requires capability bearer, not JWT/empty
                    assert (
                        await client.get(
                            f"/api/share/access/contracts/{cid}/project",
                            headers=grantee_h,
                        )
                    ).status_code == 401
                    assert (
                        await client.get(
                            f"/api/share/access/contracts/{cid}/project"
                        )
                    ).status_code == 401

                    revoke = await client.post(
                        f"/api/share/contracts/{cid}/revoke",
                        headers=owner_h,
                        json={"reason": "http done"},
                    )
                    assert revoke.status_code == 200
                    after = await client.get(
                        f"/api/share/access/contracts/{cid}/project", headers=cap_h
                    )
                    assert after.status_code in (401, 403)
            finally:
                app.dependency_overrides.pop(get_relation_db, None)
        finally:
            await engine.dispose()
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin.dispose()

    asyncio.run(run())


def test_project_e2ee_space_snapshot_contract_is_opaque_and_not_live_access():
    async def run(factory):
        seed = await _seed_project(factory)
        async with factory() as db:
            owner = await db.get(User, seed["owner"].id)
            grantee = await db.get(User, seed["grantee"].id)
            service = ShareContractService(db)
            ws_id = str(seed["ws_main"].id)
            grantee_tid = seed["t_grantee"].id
            with pytest.raises(HTTPException) as write_err:
                await service.create_contract(
                    owner,
                    grantee_tenant_id=grantee_tid,
                    resource_type="project",
                    resource_id=ws_id,
                    mode="e2ee_space",
                    scopes=["read", "write"],
                    wrapped_key="opaque-wrap",
                )
            assert write_err.value.status_code == 422
            with pytest.raises(HTTPException) as missing_wrap:
                await service.create_contract(
                    owner,
                    grantee_tenant_id=grantee_tid,
                    resource_type="project",
                    resource_id=ws_id,
                    mode="e2ee_space",
                    scopes=["read"],
                )
            assert missing_wrap.value.status_code == 422
            contract = await service.create_contract(
                owner,
                grantee_tenant_id=grantee_tid,
                resource_type="project",
                resource_id=ws_id,
                mode="e2ee_space",
                scopes=["read"],
                wrapped_key="opaque-wrap",
            )
            assert contract["mode"] == "e2ee_space"
            assert contract["meta"]["project_name"] == "Apollo 项目"
            assert contract["meta"]["snapshot_only"] is True
            await service.accept_contract(grantee, contract["id"])
            await service.upload_ciphertext(
                owner, contract["id"], ciphertext="opaque-snapshot-ciphertext"
            )
            cap = await service.issue_capability(grantee, contract["id"])
            key = await service.access_key(cap["token"], contract["id"])
            assert key["opaque"] is True
            assert key["wrapped_key"] == "opaque-wrap"
            content = await service.access_content(cap["token"], contract["id"])
            assert content["ciphertext"] == "opaque-snapshot-ciphertext"
            with pytest.raises(HTTPException) as live:
                await service.access_project(cap["token"], contract["id"])
            assert live.value.status_code == 409
    _with_db(run)


def test_share_project_route_registered():
    paths = app.openapi()["paths"]
    assert "get" in paths["/api/share/access/contracts/{contract_id}/project"]
