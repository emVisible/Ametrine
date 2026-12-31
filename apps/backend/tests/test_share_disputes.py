"""PAOS 跨实例争议治理：合同内争议发起、陈述/举证、裁决/撤回与快照摘要测试。"""

from __future__ import annotations

import asyncio
import json
import uuid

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
    PluginAudit,
    Role,
    Tenant,
    TenantMember,
    User,
)
from src.share import service as share_service_module
from src.share.service import ShareContractService


def _with_db(callback):
    schema = f"test_share_dispute_{uuid.uuid4().hex[:8]}"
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
            name="争议治理项目",
            path="/tmp/nonexistent-dispute",
            root_path="/tmp/nonexistent-dispute",
            slug="dispute",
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
                state={"focus": "争议治理测试"},
            )
        )
        task = PaTask(
            id=uuid.uuid4(),
            user_id=owner.id,
            tenant_id=t_owner.id,
            title="争议任务",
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


def test_dispute_governance_service_lifecycle_and_snapshot(monkeypatch):
    async def run(factory):
        seed = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, seed["owner"].id)
            grantee_admin = await db.get(User, seed["grantee_admin"].id)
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
            # pending contract blocks dispute governance
            with pytest.raises(HTTPException) as pending:
                await service.list_disputes(owner, project["id"])
            assert pending.value.status_code == 409
            await service.accept_contract(grantee_admin, project["id"])

            for kind, body, remedy, expected in [
                ("bad", "x", "", 422),
                ("other", "   ", "", 422),
                ("other", "x" * 2001, "", 422),
                ("other", "x", "y" * 1001, 422),
            ]:
                with pytest.raises(HTTPException) as invalid:
                    await service.open_dispute(
                        grantee_member,
                        project["id"],
                        kind=kind,
                        body=body,
                        requested_remedy=remedy,
                    )
                assert invalid.value.status_code == expected, (kind, len(body))

            with pytest.raises(HTTPException) as unrelated:
                await service.open_dispute(
                    third, project["id"], kind="other", body="无关租户"
                )
            assert unrelated.value.status_code == 404

            d1 = await service.open_dispute(
                grantee_member,
                project["id"],
                kind="deliverable_quality",
                body="交付物缺少回归测试说明" * 5,
                requested_remedy="补充测试记录并重新交付",
            )
            assert d1["status"] == "open"
            assert d1["opened_by_side"] == "grantee"
            assert d1["entries_count"] == 0
            assert set(d1) == {
                "id",
                "contract_id",
                "opened_by_side",
                "kind",
                "body",
                "requested_remedy",
                "status",
                "resolution",
                "resolution_note",
                "created_at",
                "resolved_at",
                "withdrawn_at",
                "entries_count",
            }

            for kind, body, expected in [
                ("bad", "x", 422),
                ("statement", "   ", 422),
                ("evidence", "x" * 2001, 422),
            ]:
                with pytest.raises(HTTPException) as invalid:
                    await service.add_dispute_entry(
                        grantee_member,
                        project["id"],
                        d1["id"],
                        kind=kind,
                        body=body,
                    )
                assert invalid.value.status_code == expected

            e1 = await service.add_dispute_entry(
                owner,
                project["id"],
                d1["id"],
                kind="statement",
                body="已收到，正在核对交付范围",
            )
            e2 = await service.add_dispute_entry(
                grantee_member,
                project["id"],
                d1["id"],
                kind="evidence",
                body="测试记录编号 #42",
            )
            assert e1["author_side"] == "owner"
            assert e2["author_side"] == "grantee"
            assert set(e1) == {
                "id",
                "dispute_id",
                "author_side",
                "kind",
                "body",
                "created_at",
            }

            # entry cap is enforced
            monkeypatch.setattr(share_service_module, "SHARE_DISPUTE_MAX_ENTRIES", 2)
            with pytest.raises(HTTPException) as capped:
                await service.add_dispute_entry(
                    owner,
                    project["id"],
                    d1["id"],
                    kind="statement",
                    body="第三条陈述",
                )
            assert capped.value.status_code == 409
            monkeypatch.setattr(
                share_service_module, "SHARE_DISPUTE_MAX_ENTRIES", 100
            )

            listed = await service.list_disputes(grantee_member, project["id"])
            assert listed["side"] == "grantee"
            assert listed["counts"] == {
                "open": 1,
                "resolved": 0,
                "withdrawn": 0,
                "total": 1,
            }
            assert listed["disputes"][0]["entries_count"] == 2
            detail = await service.get_dispute(owner, project["id"], d1["id"])
            assert [entry["body"] for entry in detail["entries"]] == [
                "已收到，正在核对交付范围",
                "测试记录编号 #42",
            ]
            dumped = json.dumps({"listed": listed, "detail": detail})
            for hidden in (
                "opened_by_user_id",
                "opened_by_tenant_id",
                "author_user_id",
                "author_tenant_id",
                "resolved_by",
                "withdrawn_by",
            ):
                assert hidden not in dumped

            # resolve permissions: members/grantee admin cannot resolve; owner admin can
            with pytest.raises(HTTPException) as member_resolve:
                await service.resolve_dispute(
                    grantee_member,
                    project["id"],
                    d1["id"],
                    decision="upheld",
                    note="x",
                )
            assert member_resolve.value.status_code == 403
            with pytest.raises(HTTPException) as grantee_resolve:
                await service.resolve_dispute(
                    grantee_admin,
                    project["id"],
                    d1["id"],
                    decision="upheld",
                    note="x",
                )
            assert grantee_resolve.value.status_code == 403
            with pytest.raises(HTTPException) as bad_decision:
                await service.resolve_dispute(
                    owner,
                    project["id"],
                    d1["id"],
                    decision="maybe",
                    note="x",
                )
            assert bad_decision.value.status_code == 422
            with pytest.raises(HTTPException) as blank_note:
                await service.resolve_dispute(
                    owner, project["id"], d1["id"], decision="upheld", note="   "
                )
            assert blank_note.value.status_code == 422
            with pytest.raises(HTTPException) as unrelated_resolve:
                await service.resolve_dispute(
                    third, project["id"], d1["id"], decision="upheld", note="x"
                )
            assert unrelated_resolve.value.status_code == 404

            resolved = await service.resolve_dispute(
                owner,
                project["id"],
                d1["id"],
                decision="upheld",
                note="要求补充回归测试后重新交付",
            )
            assert resolved["status"] == "resolved"
            assert resolved["resolution"] == "upheld"
            assert resolved["resolution_note"] == "要求补充回归测试后重新交付"
            assert resolved["resolved_at"] is not None
            with pytest.raises(HTTPException) as twice:
                await service.resolve_dispute(
                    owner, project["id"], d1["id"], decision="rejected", note="x"
                )
            assert twice.value.status_code == 409
            with pytest.raises(HTTPException) as late_entry:
                await service.add_dispute_entry(
                    owner,
                    project["id"],
                    d1["id"],
                    kind="statement",
                    body="裁决后补充",
                )
            assert late_entry.value.status_code == 409
            with pytest.raises(HTTPException) as resolved_withdraw:
                await service.withdraw_dispute(grantee_admin, project["id"], d1["id"])
            assert resolved_withdraw.value.status_code == 409

            # owner-opened dispute can only be withdrawn by owner admin
            d2 = await service.open_dispute(
                owner, project["id"], kind="timeline", body="交付延期"
            )
            with pytest.raises(HTTPException) as wrong_side:
                await service.withdraw_dispute(grantee_admin, project["id"], d2["id"])
            assert wrong_side.value.status_code == 403
            with pytest.raises(HTTPException) as member_withdraw:
                await service.withdraw_dispute(
                    grantee_member, project["id"], d2["id"]
                )
            assert member_withdraw.value.status_code == 403
            withdrawn = await service.withdraw_dispute(owner, project["id"], d2["id"])
            assert withdrawn["status"] == "withdrawn"
            assert withdrawn["withdrawn_at"] is not None
            with pytest.raises(HTTPException) as resolve_withdrawn:
                await service.resolve_dispute(
                    owner, project["id"], d2["id"], decision="rejected", note="x"
                )
            assert resolve_withdrawn.value.status_code == 409

            # grantee-opened dispute can be withdrawn by grantee admin
            d3 = await service.open_dispute(
                grantee_member,
                project["id"],
                kind="scope_violation",
                body="访问范围存在异议",
            )
            withdrawn3 = await service.withdraw_dispute(
                grantee_admin, project["id"], d3["id"]
            )
            assert withdrawn3["status"] == "withdrawn"

            # open long dispute -> snapshot counts + clipped open list without author IDs
            d4 = await service.open_dispute(
                grantee_member,
                project["id"],
                kind="evidence_discrepancy",
                body="证据不一致" * 100,
            )
            cap = await service.issue_capability(grantee_admin, project["id"])
            access = await service.access_project(cap["token"], project["id"])
            disputes = access["disputes"]
            assert disputes["open_count"] == 1
            assert disputes["resolved_count"] == 1
            assert disputes["withdrawn_count"] == 2
            open_item = disputes["open_disputes"][0]
            assert open_item["id"] == d4["id"]
            assert open_item["opened_by_side"] == "grantee"
            assert len(open_item["body"]) == 300
            assert set(open_item) == {
                "id",
                "opened_by_side",
                "kind",
                "body",
                "status",
                "created_at",
            }
            dumped_snapshot = json.dumps(disputes)
            for hidden in ("author_user_id", "opened_by_user_id", "resolved_by"):
                assert hidden not in dumped_snapshot

            # agent_task contract also supports disputes and snapshot
            task_contract = await service.create_contract(
                owner,
                grantee_tenant_id=seed["t_grantee"].id,
                resource_type="agent_task",
                resource_id=str(seed["task"].id),
                mode="trusted_local_node",
                scopes=["read"],
            )
            await service.accept_contract(grantee_admin, task_contract["id"])
            task_dispute = await service.open_dispute(
                grantee_member,
                task_contract["id"],
                kind="deliverable_quality",
                body="任务报告缺少验证证据",
            )
            task_cap = await service.issue_capability(grantee_admin, task_contract["id"])
            task_access = await service.access_agent_task(
                task_cap["token"], task_contract["id"]
            )
            assert task_access["disputes"]["open_count"] == 1
            assert task_access["disputes"]["open_disputes"][0]["id"] == task_dispute["id"]

            # database contract is not eligible for dispute governance
            db_row = (await db.execute(select(Database))).scalars().first()
            db_contract = await service.create_contract(
                owner,
                grantee_tenant_id=seed["t_grantee"].id,
                resource_type="database",
                resource_id=str(db_row.id),
                mode="trusted_local_node",
                scopes=["read"],
            )
            await service.accept_contract(grantee_admin, db_contract["id"])
            with pytest.raises(HTTPException) as unsupported:
                await service.list_disputes(owner, db_contract["id"])
            assert unsupported.value.status_code == 409

            # revoked contract blocks dispute operations
            await service.revoke_contract(owner, project["id"], reason="done")
            with pytest.raises(HTTPException) as revoked_list:
                await service.list_disputes(owner, project["id"])
            assert revoked_list.value.status_code == 409
            with pytest.raises(HTTPException) as revoked_open:
                await service.open_dispute(
                    grantee_member, project["id"], kind="other", body="撤销后发起"
                )
            assert revoked_open.value.status_code == 409

            audits = set(
                (
                    await db.execute(
                        select(PluginAudit.action).where(
                            PluginAudit.profile == "share"
                        )
                    )
                ).scalars().all()
            )
            assert {
                "share_contract_dispute_open",
                "share_contract_dispute_entry_add",
                "share_contract_dispute_resolve",
                "share_contract_dispute_withdraw",
            } <= audits

    _with_db(run)


def test_dispute_governance_http_api_and_routes():
    schema = f"test_share_dispute_api_{uuid.uuid4().hex[:8]}"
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
                    third_h = {"Authorization": f"Bearer {_token(seed['third'].id)}"}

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
                    assert (
                        await client.post(
                            f"/api/share/contracts/{cid}/accept", headers=grantee_h
                        )
                    ).status_code == 200

                    opened = await client.post(
                        f"/api/share/contracts/{cid}/disputes",
                        headers=member_h,
                        json={
                            "kind": "deliverable_quality",
                            "body": "交付物缺少验收说明",
                            "requested_remedy": "补充验收说明",
                        },
                    )
                    assert opened.status_code == 200, opened.text
                    dispute = opened.json()["data"]
                    did = dispute["id"]
                    assert dispute["status"] == "open"
                    assert dispute["opened_by_side"] == "grantee"

                    listed = await client.get(
                        f"/api/share/contracts/{cid}/disputes", headers=owner_h
                    )
                    assert listed.status_code == 200
                    assert listed.json()["data"]["disputes"][0]["id"] == did
                    assert listed.json()["data"]["counts"]["open"] == 1

                    entry_resp = await client.post(
                        f"/api/share/contracts/{cid}/disputes/{did}/entries",
                        headers=owner_h,
                        json={"kind": "statement", "body": "收到，正在核对"},
                    )
                    assert entry_resp.status_code == 200, entry_resp.text
                    detail = await client.get(
                        f"/api/share/contracts/{cid}/disputes/{did}",
                        headers=grantee_h,
                    )
                    assert detail.status_code == 200
                    assert detail.json()["data"]["entries"][0]["body"] == "收到，正在核对"

                    assert (
                        await client.post(
                            f"/api/share/contracts/{cid}/disputes/{did}/resolve",
                            headers=member_h,
                            json={"decision": "upheld", "note": "不能决议"},
                        )
                    ).status_code == 403
                    resolved = await client.post(
                        f"/api/share/contracts/{cid}/disputes/{did}/resolve",
                        headers=owner_h,
                        json={"decision": "upheld", "note": "要求补充验收说明"},
                    )
                    assert resolved.status_code == 200
                    assert resolved.json()["data"]["status"] == "resolved"
                    assert resolved.json()["data"]["resolution"] == "upheld"
                    assert (
                        await client.post(
                            f"/api/share/contracts/{cid}/disputes/{did}/withdraw",
                            headers=grantee_h,
                        )
                    ).status_code == 409

                    second = await client.post(
                        f"/api/share/contracts/{cid}/disputes",
                        headers=owner_h,
                        json={"kind": "timeline", "body": "交付延期"},
                    )
                    assert second.status_code == 200
                    second_id = second.json()["data"]["id"]
                    assert (
                        await client.post(
                            f"/api/share/contracts/{cid}/disputes/{second_id}/withdraw",
                            headers=grantee_h,
                        )
                    ).status_code == 403
                    withdrawn = await client.post(
                        f"/api/share/contracts/{cid}/disputes/{second_id}/withdraw",
                        headers=owner_h,
                    )
                    assert withdrawn.status_code == 200
                    assert withdrawn.json()["data"]["status"] == "withdrawn"

                    unrelated = await client.get(
                        f"/api/share/contracts/{cid}/disputes", headers=third_h
                    )
                    assert unrelated.status_code == 404
            finally:
                app.dependency_overrides.pop(get_relation_db, None)
        finally:
            await engine.dispose()
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin.dispose()

    asyncio.run(run())


def test_share_dispute_routes_registered():
    paths = app.openapi()["paths"]
    base = "/api/share/contracts/{contract_id}/disputes"
    assert "get" in paths[base]
    assert "post" in paths[base]
    assert "get" in paths[f"{base}/{{dispute_id}}"]
    assert "post" in paths[f"{base}/{{dispute_id}}/entries"]
    assert "post" in paths[f"{base}/{{dispute_id}}/resolve"]
    assert "post" in paths[f"{base}/{{dispute_id}}/withdraw"]
