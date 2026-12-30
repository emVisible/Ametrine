"""PAOS Wave 4：共享合同协作批注（project/agent_task）测试。"""

from __future__ import annotations

import asyncio
import json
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
    BuildWorkspace,
    Database,
    PaProjectState,
    PaTask,
    Role,
    ShareContract,
    ShareContractNote,
    Tenant,
    TenantMember,
    User,
)
from src.share.service import ShareContractService


def _with_db(callback):
    schema = f"test_share_collab_{uuid.uuid4().hex[:8]}"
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


async def _make_actor(db, tag: str, *, role_id: int, member_role: str = "owner"):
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
    db.add(TenantMember(tenant_id=tenant.id, user_id=user.id, role=member_role))
    await db.flush()
    return user, tenant


async def _seed(factory):
    async with factory() as db:
        db.add(Role(id=1, name="user"))
        await db.flush()
        owner, t_owner = await _make_actor(db, "owner", role_id=1)
        grantee_admin, t_grantee = await _make_actor(db, "grantee-admin", role_id=1)
        grantee_member = User(
            name=f"grantee-member-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            personal_tenant_id=t_grantee.id,
            tenant_id=t_grantee.id,
        )
        db.add(grantee_member)
        await db.flush()
        db.add(
            TenantMember(
                tenant_id=t_grantee.id, user_id=grantee_member.id, role="member"
            )
        )
        await db.flush()
        third, t_third = await _make_actor(db, "third", role_id=1)
        workspace = BuildWorkspace(
            id=uuid.uuid4(),
            tenant_id=t_owner.id,
            user_id=owner.id,
            name="协作项目",
            path="/tmp/nonexistent-collab",
            root_path="/tmp/nonexistent-collab",
            slug="collab",
            capabilities={},
            meta={"managed": True},
        )
        db.add(workspace)
        await db.flush()
        db.add(
            PaProjectState(
                workspace_id=workspace.id,
                user_id=owner.id,
                tenant_id=t_owner.id,
                revision=1,
                state={"focus": "协作批注测试"},
            )
        )
        task = PaTask(
            id=uuid.uuid4(),
            user_id=owner.id,
            tenant_id=t_owner.id,
            title="协作任务",
            goal="goal",
            stage="running",
        )
        db.add(task)
        db.add(
            Database(
                name=f"kb-{uuid.uuid4().hex[:6]}",
                description="owner",
                tenant_id=t_owner.id,
                is_active=True,
            )
        )
        await db.commit()
        for user in (owner, grantee_admin, grantee_member, third):
            await db.refresh(user)
        return {
            "owner": owner,
            "grantee_admin": grantee_admin,
            "grantee_member": grantee_member,
            "third": third,
            "t_owner": t_owner,
            "t_grantee": t_grantee,
            "t_third": t_third,
            "workspace": workspace,
            "task": task,
        }


def _token(user_id: int, tv: int = 0, tid: int | None = None) -> str:
    payload: dict = {"sub": str(user_id), "tv": int(tv)}
    if tid is not None:
        payload["tid"] = int(tid)
    return jwt.encode(payload, secret_key, algorithm=algorithm)


def test_collaboration_notes_service_lifecycle_and_snapshot():
    async def run(factory):
        seed = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, seed["owner"].id)
            grantee = await db.get(User, seed["grantee_admin"].id)
            grantee_member = await db.get(User, seed["grantee_member"].id)
            third = await db.get(User, seed["third"].id)
            service = ShareContractService(db)

            project = await service.create_contract(
                owner,
                grantee_tenant_id=seed["t_grantee"].id,
                resource_type="project",
                resource_id=str(seed["workspace"].id),
                mode="trusted_local_node",
                scopes=["read"],
            )
            # pending contract blocks notes
            with pytest.raises(HTTPException) as pending:
                await service.list_notes(owner, project["id"])
            assert pending.value.status_code == 409

            await service.accept_contract(grantee, project["id"])

            # validation
            for kind, body, expected in [
                ("bad", "x", 422),
                ("comment", "   ", 422),
                ("suggestion", "x" * 2001, 422),
            ]:
                with pytest.raises(HTTPException) as invalid:
                    await service.create_note(
                        grantee_member, project["id"], kind=kind, body=body
                    )
                assert invalid.value.status_code == expected, (kind, body[:10])

            with pytest.raises(HTTPException) as unrelated:
                await service.list_notes(third, project["id"])
            assert unrelated.value.status_code == 404

            g_suggestion = await service.create_note(
                grantee_member,
                project["id"],
                kind="suggestion",
                body="建议补充验收步骤",
            )
            assert g_suggestion["author_side"] == "grantee"
            assert g_suggestion["kind"] == "suggestion"
            assert g_suggestion["status"] == "open"
            assert set(g_suggestion) == {
                "id",
                "contract_id",
                "author_side",
                "kind",
                "body",
                "status",
                "created_at",
                "resolved_at",
            }
            o_note = await service.create_note(
                owner, project["id"], kind="comment", body="已收到，评估中"
            )
            assert o_note["author_side"] == "owner"
            g_long = await service.create_note(
                grantee,
                project["id"],
                kind="comment",
                body="长批注" * 500,
            )

            # member cannot resolve; grantee admin cannot resolve; owner can resolve only grantee notes
            with pytest.raises(HTTPException) as member_resolve:
                await service.resolve_note(
                    grantee_member, project["id"], g_suggestion["id"], decision="accepted"
                )
            assert member_resolve.value.status_code == 403
            with pytest.raises(HTTPException) as grantee_resolve:
                await service.resolve_note(
                    grantee, project["id"], g_suggestion["id"], decision="accepted"
                )
            assert grantee_resolve.value.status_code == 403
            with pytest.raises(HTTPException) as owner_note_resolve:
                await service.resolve_note(
                    owner, project["id"], o_note["id"], decision="accepted"
                )
            assert owner_note_resolve.value.status_code == 409
            with pytest.raises(HTTPException) as bad_decision:
                await service.resolve_note(
                    owner, project["id"], g_suggestion["id"], decision="maybe"
                )
            assert bad_decision.value.status_code == 422

            resolved = await service.resolve_note(
                owner, project["id"], g_suggestion["id"], decision="accepted"
            )
            assert resolved["status"] == "accepted"
            assert resolved["resolved_at"] is not None
            with pytest.raises(HTTPException) as twice:
                await service.resolve_note(
                    owner, project["id"], g_suggestion["id"], decision="declined"
                )
            assert twice.value.status_code == 409

            listed = await service.list_notes(grantee_member, project["id"])
            assert listed["side"] == "grantee"
            assert [item["id"] for item in listed["notes"]] == [
                g_suggestion["id"],
                o_note["id"],
                g_long["id"],
            ]
            owner_list = await service.list_notes(owner, project["id"])
            assert owner_list["side"] == "owner"

            # snapshot includes only open notes, clipped body, and no author ids
            cap = await service.issue_capability(grantee, project["id"])
            access = await service.access_project(cap["token"], project["id"])
            collab = access["collaboration"]
            assert collab["open_count"] == 2
            assert len(collab["open_notes"]) == 2
            assert [n["id"] for n in collab["open_notes"]] == [
                o_note["id"],
                g_long["id"],
            ]
            assert len(collab["open_notes"][1]["body"]) == 500
            assert set(collab["open_notes"][0]) == {
                "id",
                "author_side",
                "kind",
                "body",
                "status",
                "created_at",
            }
            dumped_collab = json.dumps(collab)
            for hidden in ("author_user_id", "author_tenant_id", "resolved_by"):
                assert hidden not in dumped_collab

            # agent_task contract also supports notes and snapshot
            task_contract = await service.create_contract(
                owner,
                grantee_tenant_id=seed["t_grantee"].id,
                resource_type="agent_task",
                resource_id=str(seed["task"].id),
                mode="trusted_local_node",
                scopes=["read"],
            )
            await service.accept_contract(grantee, task_contract["id"])
            task_note = await service.create_note(
                grantee_member,
                task_contract["id"],
                kind="suggestion",
                body="任务建议",
            )
            task_cap = await service.issue_capability(grantee, task_contract["id"])
            task_access = await service.access_agent_task(
                task_cap["token"], task_contract["id"]
            )
            assert task_access["collaboration"]["open_count"] == 1
            assert task_access["collaboration"]["open_notes"][0]["id"] == task_note["id"]

            # database contract is not a collaboration contract
            db_row = (await db.execute(select(Database))).scalars().first()
            db_contract = await service.create_contract(
                owner,
                grantee_tenant_id=seed["t_grantee"].id,
                resource_type="database",
                resource_id=str(db_row.id),
                mode="trusted_local_node",
                scopes=["read"],
            )
            await service.accept_contract(grantee, db_contract["id"])
            with pytest.raises(HTTPException) as unsupported:
                await service.list_notes(owner, db_contract["id"])
            assert unsupported.value.status_code == 409

            # revoked and expired contracts block notes
            await service.revoke_contract(owner, project["id"], reason="done")
            with pytest.raises(HTTPException) as revoked:
                await service.create_note(
                    grantee_member, project["id"], kind="comment", body="late"
                )
            assert revoked.value.status_code == 409
            with pytest.raises(HTTPException) as revoked_list:
                await service.list_notes(owner, project["id"])
            assert revoked_list.value.status_code == 409

            await service.revoke_contract(owner, task_contract["id"], reason="done")
            expired_contract = await service.create_contract(
                owner,
                grantee_tenant_id=seed["t_grantee"].id,
                resource_type="agent_task",
                resource_id=str(seed["task"].id),
                mode="trusted_local_node",
                scopes=["read"],
            )
            await service.accept_contract(grantee, expired_contract["id"])
            row = await db.get(ShareContract, uuid.UUID(expired_contract["id"]))
            row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
            await db.commit()
            with pytest.raises(HTTPException) as expired:
                await service.list_notes(grantee, expired_contract["id"])
            assert expired.value.status_code == 409

            audits = (
                await db.execute(
                    text(
                        "select action from plugin_audit where target = :cid"
                    ),
                    {"cid": project["id"]},
                )
            ).scalars().all()
            assert {"collaboration_note_create", "collaboration_note_resolve"} <= set(
                audits
            )

    _with_db(run)


def test_collaboration_notes_http_api_and_routes():
    schema = f"test_share_collab_api_{uuid.uuid4().hex[:8]}"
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
                    owner_h = {"Authorization": f"Bearer {_token(seed['owner'].id)}"}
                    grantee_h = {
                        "Authorization": f"Bearer {_token(seed['grantee_admin'].id)}"
                    }
                    member_h = {
                        "Authorization": f"Bearer {_token(seed['grantee_member'].id)}"
                    }
                    create = await client.post(
                        "/api/share/contracts",
                        headers=owner_h,
                        json={
                            "grantee_tenant_id": seed["t_grantee"].id,
                            "resource_type": "project",
                            "resource_id": str(seed["workspace"].id),
                            "mode": "trusted_local_node",
                            "scopes": ["read"],
                        },
                    )
                    assert create.status_code == 200, create.text
                    cid = create.json()["data"]["id"]
                    accept = await client.post(
                        f"/api/share/contracts/{cid}/accept", headers=grantee_h
                    )
                    assert accept.status_code == 200

                    note_resp = await client.post(
                        f"/api/share/contracts/{cid}/notes",
                        headers=member_h,
                        json={"kind": "suggestion", "body": "补充部署检查"},
                    )
                    assert note_resp.status_code == 200, note_resp.text
                    note = note_resp.json()["data"]
                    assert note["status"] == "open"
                    note_id = note["id"]

                    listed = await client.get(
                        f"/api/share/contracts/{cid}/notes", headers=owner_h
                    )
                    assert listed.status_code == 200
                    assert listed.json()["data"]["notes"][0]["id"] == note_id
                    assert (
                        await client.post(
                            f"/api/share/contracts/{cid}/notes/{note_id}/resolve",
                            headers=member_h,
                            json={"decision": "accepted"},
                        )
                    ).status_code == 403
                    resolved = await client.post(
                        f"/api/share/contracts/{cid}/notes/{note_id}/resolve",
                        headers=owner_h,
                        json={"decision": "accepted"},
                    )
                    assert resolved.status_code == 200
                    assert resolved.json()["data"]["status"] == "accepted"

                    revoke = await client.post(
                        f"/api/share/contracts/{cid}/revoke",
                        headers=owner_h,
                        json={"reason": "done"},
                    )
                    assert revoke.status_code == 200
                    assert (
                        await client.get(
                            f"/api/share/contracts/{cid}/notes", headers=owner_h
                        )
                    ).status_code == 409
            finally:
                app.dependency_overrides.pop(get_relation_db, None)
        finally:
            await engine.dispose()
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin.dispose()

    asyncio.run(run())


def test_share_collaboration_routes_registered():
    paths = app.openapi()["paths"]
    assert "get" in paths["/api/share/contracts/{contract_id}/notes"]
    assert "post" in paths["/api/share/contracts/{contract_id}/notes"]
    assert "post" in paths["/api/share/contracts/{contract_id}/notes/{note_id}/resolve"]
