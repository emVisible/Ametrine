"""PAOS Wave 5：共享合同写协作（项目提案落地 + 任务输入）测试。"""

from __future__ import annotations

import asyncio
import json
import uuid

import httpx
import pytest
from fastapi import HTTPException
from jose import jwt
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from main import app
from src.client import get_relation_db
from src.config import algorithm, postgre_addr, secret_key
from src.models import (
    Base,
    BuildWorkspace,
    Database,
    PaEffect,
    PaProjectLog,
    PaProjectState,
    PaTask,
    PaTaskEvent,
    PaTaskInput,
    Role,
    ShareContract,
    ShareContractProposal,
    Tenant,
    TenantMember,
    User,
)
from src.share.service import ShareContractService


def _with_db(callback):
    schema = f"test_share_write_{uuid.uuid4().hex[:8]}"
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


async def _seed(factory):
    async with factory() as db:
        db.add(Role(id=1, name="user"))
        await db.flush()
        owner, t_owner = await _make_actor(db, "owner", role_id=1)
        grantee_admin, t_grantee = await _make_actor(db, "grantee", role_id=1)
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
        third, t_third = await _make_actor(db, "third", role_id=1)
        workspace = BuildWorkspace(
            id=uuid.uuid4(),
            tenant_id=t_owner.id,
            user_id=owner.id,
            name="写协作项目",
            path="/tmp/nonexistent-write-collab",
            root_path="/tmp/nonexistent-write-collab",
            slug="write-collab",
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
                state={"focus": "写协作", "decisions": []},
            )
        )
        running_task = PaTask(
            id=uuid.uuid4(),
            user_id=owner.id,
            tenant_id=t_owner.id,
            title="运行中任务",
            goal="goal",
            stage="running",
        )
        done_task = PaTask(
            id=uuid.uuid4(),
            user_id=owner.id,
            tenant_id=t_owner.id,
            title="已完成任务",
            goal="goal",
            stage="done",
        )
        db.add_all([running_task, done_task])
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
            "running_task": running_task,
            "done_task": done_task,
        }


def _token(user_id: int, tv: int = 0) -> str:
    return jwt.encode({"sub": str(user_id), "tv": int(tv)}, secret_key, algorithm=algorithm)


def test_project_proposal_and_task_input_service_flow():
    async def run(factory):
        seed = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, seed["owner"].id)
            grantee = await db.get(User, seed["grantee_admin"].id)
            grantee_member = await db.get(User, seed["grantee_member"].id)
            third = await db.get(User, seed["third"].id)
            service = ShareContractService(db)
            workspace = await db.get(BuildWorkspace, seed["workspace"].id)

            # read+write contracts are allowed for project/agent_task; artifact still read-only is covered elsewhere
            project = await service.create_contract(
                owner,
                grantee_tenant_id=seed["t_grantee"].id,
                resource_type="project",
                resource_id=str(workspace.id),
                mode="trusted_local_node",
                scopes=["read", "write"],
            )
            assert project["scopes"] == ["read", "write"]
            await service.accept_contract(grantee, project["id"])
            cap_ro = await service.issue_capability(
                grantee, project["id"], scopes=["read"]
            )
            assert cap_ro["scopes"] == ["share:read"]
            cap_rw = await service.issue_capability(grantee, project["id"])
            assert cap_rw["scopes"] == ["share:read", "share:write"]

            with pytest.raises(HTTPException) as read_only:
                await service.submit_project_proposal(
                    cap_ro["token"],
                    project["id"],
                    kind="decision",
                    text="只读令牌不能提交",
                )
            assert read_only.value.status_code in (401, 403)

            for kind, body, expected in [
                ("bad", "x", 422),
                ("decision", "   ", 422),
                ("decision", "x" * 2001, 422),
            ]:
                with pytest.raises(HTTPException) as invalid:
                    await service.submit_project_proposal(
                        cap_rw["token"], project["id"], kind=kind, text=body
                    )
                assert invalid.value.status_code == expected

            p1 = await service.submit_project_proposal(
                cap_rw["token"],
                project["id"],
                kind="decision",
                text="采用方案 A",
            )
            assert p1["status"] == "open"
            assert p1["applied_log_id"] is None
            assert set(p1) == {
                "id",
                "contract_id",
                "kind",
                "text",
                "status",
                "applied_log_id",
                "created_at",
                "resolved_at",
            }
            assert "author_user_id" not in json.dumps(p1)
            p2 = await service.submit_project_proposal(
                cap_rw["token"],
                project["id"],
                kind="note",
                text="补充背景说明",
            )
            p3 = await service.submit_project_proposal(
                cap_rw["token"],
                project["id"],
                kind="constraint",
                text="不引入新依赖",
            )

            listed = await service.list_proposals(grantee_member, project["id"])
            assert listed["side"] == "grantee"
            assert [item["id"] for item in listed["proposals"]] == [
                p1["id"],
                p2["id"],
                p3["id"],
            ]
            token_list = await service.list_project_proposals(
                cap_ro["token"], project["id"]
            )
            assert [item["status"] for item in token_list["proposals"]] == [
                "open",
                "open",
                "open",
            ]
            with pytest.raises(HTTPException) as unrelated:
                await service.list_proposals(third, project["id"])
            assert unrelated.value.status_code == 404

            with pytest.raises(HTTPException) as member_resolve:
                await service.resolve_proposal(
                    grantee_member, project["id"], p1["id"], decision="accepted"
                )
            assert member_resolve.value.status_code == 403
            with pytest.raises(HTTPException) as grantee_resolve:
                await service.resolve_proposal(
                    grantee, project["id"], p1["id"], decision="accepted"
                )
            assert grantee_resolve.value.status_code == 403
            with pytest.raises(HTTPException) as bad_decision:
                await service.resolve_proposal(
                    owner, project["id"], p1["id"], decision="maybe"
                )
            assert bad_decision.value.status_code == 422

            accepted = await service.resolve_proposal(
                owner, project["id"], p1["id"], decision="accepted"
            )
            assert accepted["status"] == "accepted"
            assert accepted["applied_log_id"] is not None
            log_row = await db.get(PaProjectLog, accepted["applied_log_id"])
            assert log_row is not None
            assert log_row.kind == "decision"
            assert log_row.status == "applied"
            assert log_row.summary == "采用方案 A"
            assert log_row.actor == "share_contract"
            assert log_row.source["contract_id"] == project["id"]
            assert log_row.source["proposal_id"] == p1["id"]
            assert log_row.payload["text"] == "采用方案 A"
            state_row = await db.get(PaProjectState, workspace.id)
            assert any(
                item.get("text") == "采用方案 A"
                for item in (state_row.state or {}).get("decisions", [])
            )
            with pytest.raises(HTTPException) as twice:
                await service.resolve_proposal(
                    owner, project["id"], p1["id"], decision="declined"
                )
            assert twice.value.status_code == 409

            log_count_before = int(
                await db.scalar(
                    select(func.count())
                    .select_from(PaProjectLog)
                    .where(PaProjectLog.workspace_id == workspace.id)
                )
                or 0
            )
            declined = await service.resolve_proposal(
                owner, project["id"], p3["id"], decision="declined"
            )
            assert declined["status"] == "declined"
            assert declined["applied_log_id"] is None
            log_count_after = int(
                await db.scalar(
                    select(func.count())
                    .select_from(PaProjectLog)
                    .where(PaProjectLog.workspace_id == workspace.id)
                )
                or 0
            )
            assert log_count_after == log_count_before

            # archived workspace blocks submit and resolve
            workspace.archived_at = __import__("datetime").datetime.now(
                __import__("datetime").timezone.utc
            )
            await db.commit()
            with pytest.raises(HTTPException) as archived_submit:
                await service.submit_project_proposal(
                    cap_rw["token"], project["id"], kind="note", text="归档后"
                )
            assert archived_submit.value.status_code == 404
            with pytest.raises(HTTPException) as archived_resolve:
                await service.resolve_proposal(
                    owner, project["id"], p2["id"], decision="accepted"
                )
            assert archived_resolve.value.status_code == 404
            workspace.archived_at = None
            await db.commit()

            # task input write flow
            task_contract = await service.create_contract(
                owner,
                grantee_tenant_id=seed["t_grantee"].id,
                resource_type="agent_task",
                resource_id=str(seed["running_task"].id),
                mode="trusted_local_node",
                scopes=["read", "write"],
            )
            assert task_contract["scopes"] == ["read", "write"]
            await service.accept_contract(grantee, task_contract["id"])
            task_ro = await service.issue_capability(
                grantee, task_contract["id"], scopes=["read"]
            )
            task_rw = await service.issue_capability(grantee, task_contract["id"])
            assert task_rw["scopes"] == ["share:read", "share:write"]

            with pytest.raises(HTTPException) as ro_input:
                await service.submit_agent_task_input(
                    task_ro["token"], task_contract["id"], text="只读不能写"
                )
            assert ro_input.value.status_code in (401, 403)
            for body, expected in [("   ", 422), ("x" * 4001, 422)]:
                with pytest.raises(HTTPException) as invalid:
                    await service.submit_agent_task_input(
                        task_rw["token"], task_contract["id"], text=body
                    )
                assert invalid.value.status_code == expected
            with pytest.raises(HTTPException) as too_long_request:
                await service.submit_agent_task_input(
                    task_rw["token"],
                    task_contract["id"],
                    text="x",
                    request_id="r" * 86,
                )
            assert too_long_request.value.status_code == 422

            first = await service.submit_agent_task_input(
                task_rw["token"],
                task_contract["id"],
                text="请补充测试报告",
                request_id="req-1",
            )
            assert first["status"] == "pending"
            assert first["source"] == "share_contract"
            assert first["idempotent"] is False
            assert "author_user_id" not in json.dumps(first)
            input_row = await db.get(PaTaskInput, uuid.UUID(first["id"]))
            assert input_row.task_id == seed["running_task"].id
            assert input_row.text == "请补充测试报告"
            assert input_row.request_id == f"share:{task_contract['id']}:req-1"
            assert input_row.meta["source"] == "share_contract"
            assert input_row.meta["share_contract_id"] == task_contract["id"]
            assert input_row.meta["author_tenant_id"] == seed["t_grantee"].id

            events = (
                await db.execute(
                    select(PaTaskEvent).where(
                        PaTaskEvent.task_id == seed["running_task"].id,
                        PaTaskEvent.type == "task/input_queued",
                    )
                )
            ).scalars().all()
            assert len(events) == 1
            assert events[0].payload["input_id"] == first["id"]
            assert events[0].payload["source"] == "share_contract"
            effect = await db.scalar(
                select(PaEffect).where(PaEffect.dedupe_key == f"input:{first['id']}")
            )
            assert effect is not None
            assert effect.kind == "task_input"
            assert effect.status == "pending"
            assert effect.user_id == seed["owner"].id
            assert effect.task_id == seed["running_task"].id

            again = await service.submit_agent_task_input(
                task_rw["token"],
                task_contract["id"],
                text="请补充测试报告",
                request_id="req-1",
            )
            assert again["idempotent"] is True
            assert again["id"] == first["id"]
            inputs_count = int(
                await db.scalar(
                    select(func.count())
                    .select_from(PaTaskInput)
                    .where(PaTaskInput.task_id == seed["running_task"].id)
                )
                or 0
            )
            assert inputs_count == 1

            # wrong contract types (fresh project token after task accept bumped acl_epoch)
            fresh_project_cap = await service.issue_capability(grantee, project["id"])
            with pytest.raises(HTTPException) as wrong_project:
                await service.submit_agent_task_input(
                    fresh_project_cap["token"], project["id"], text="错合同"
                )
            assert wrong_project.value.status_code == 409
            with pytest.raises(HTTPException) as wrong_task:
                await service.submit_project_proposal(
                    task_rw["token"],
                    task_contract["id"],
                    kind="note",
                    text="错合同",
                )
            assert wrong_task.value.status_code == 409

            # terminal task rejects input
            done_contract = await service.create_contract(
                owner,
                grantee_tenant_id=seed["t_grantee"].id,
                resource_type="agent_task",
                resource_id=str(seed["done_task"].id),
                mode="trusted_local_node",
                scopes=["read", "write"],
            )
            await service.accept_contract(grantee, done_contract["id"])
            done_cap = await service.issue_capability(grantee, done_contract["id"])
            with pytest.raises(HTTPException) as terminal:
                await service.submit_agent_task_input(
                    done_cap["token"], done_contract["id"], text="太晚了"
                )
            assert terminal.value.status_code == 409

            # revoke blocks writes immediately
            await service.revoke_contract(owner, project["id"], reason="done")
            with pytest.raises(HTTPException) as revoked_project:
                await service.submit_project_proposal(
                    cap_rw["token"], project["id"], kind="note", text="late"
                )
            assert revoked_project.value.status_code in (401, 403)
            with pytest.raises(HTTPException) as revoked_list:
                await service.list_proposals(owner, project["id"])
            assert revoked_list.value.status_code == 409
            await service.revoke_contract(owner, task_contract["id"], reason="done")
            with pytest.raises(HTTPException) as revoked_task:
                await service.submit_agent_task_input(
                    task_rw["token"], task_contract["id"], text="late"
                )
            assert revoked_task.value.status_code in (401, 403)

            audits = (
                await db.execute(
                    text("select action from plugin_audit where target = :cid"),
                    {"cid": project["id"]},
                )
            ).scalars().all()
            assert {"project_proposal_submit", "project_proposal_resolve"} <= set(audits)
            task_audits = (
                await db.execute(
                    text("select action from plugin_audit where target = :cid"),
                    {"cid": task_contract["id"]},
                )
            ).scalars().all()
            assert "agent_task_input_submit" in task_audits

    _with_db(run)


def test_write_collaboration_http_end_to_end_and_routes():
    schema = f"test_share_write_api_{uuid.uuid4().hex[:8]}"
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
                    create_project = await client.post(
                        "/api/share/contracts",
                        headers=owner_h,
                        json={
                            "grantee_tenant_id": seed["t_grantee"].id,
                            "resource_type": "project",
                            "resource_id": str(seed["workspace"].id),
                            "mode": "trusted_local_node",
                            "scopes": ["read", "write"],
                        },
                    )
                    assert create_project.status_code == 200, create_project.text
                    pcid = create_project.json()["data"]["id"]
                    assert create_project.json()["data"]["scopes"] == ["read", "write"]
                    assert (
                        await client.post(
                            f"/api/share/contracts/{pcid}/accept", headers=grantee_h
                        )
                    ).status_code == 200
                    pcap = await client.post(
                        f"/api/share/contracts/{pcid}/capabilities", headers=grantee_h
                    )
                    assert pcap.status_code == 200
                    pcap_data = pcap.json()["data"]
                    assert pcap_data["scopes"] == ["share:read", "share:write"]
                    pcap_h = {"Authorization": f"Bearer {pcap_data['token']}"}

                    submitted = await client.post(
                        f"/api/share/access/contracts/{pcid}/project/proposals",
                        headers=pcap_h,
                        json={"kind": "next_step", "text": "下周完成验收"},
                    )
                    assert submitted.status_code == 200, submitted.text
                    proposal = submitted.json()["data"]
                    pid = proposal["id"]

                    token_list = await client.get(
                        f"/api/share/access/contracts/{pcid}/project/proposals",
                        headers=pcap_h,
                    )
                    assert token_list.status_code == 200
                    assert token_list.json()["data"]["proposals"][0]["id"] == pid

                    jwt_list = await client.get(
                        f"/api/share/contracts/{pcid}/proposals", headers=owner_h
                    )
                    assert jwt_list.status_code == 200
                    assert jwt_list.json()["data"]["side"] == "owner"

                    resolved = await client.post(
                        f"/api/share/contracts/{pcid}/proposals/{pid}/resolve",
                        headers=owner_h,
                        json={"decision": "accepted"},
                    )
                    assert resolved.status_code == 200, resolved.text
                    assert resolved.json()["data"]["status"] == "accepted"
                    assert resolved.json()["data"]["applied_log_id"] is not None

                    state_resp = await client.get(
                        f"/api/pa/projects/{seed['workspace'].id}/state",
                        headers=owner_h,
                    )
                    assert state_resp.status_code == 200, state_resp.text
                    state_payload = state_resp.json()["data"]
                    assert any(
                        item.get("text") == "下周完成验收"
                        for item in state_payload["state"].get("next_steps", [])
                    )

                    create_task = await client.post(
                        "/api/share/contracts",
                        headers=owner_h,
                        json={
                            "grantee_tenant_id": seed["t_grantee"].id,
                            "resource_type": "agent_task",
                            "resource_id": str(seed["running_task"].id),
                            "mode": "trusted_local_node",
                            "scopes": ["read", "write"],
                        },
                    )
                    assert create_task.status_code == 200, create_task.text
                    tcid = create_task.json()["data"]["id"]
                    await client.post(
                        f"/api/share/contracts/{tcid}/accept", headers=grantee_h
                    )
                    tcap = await client.post(
                        f"/api/share/contracts/{tcid}/capabilities", headers=grantee_h
                    )
                    tcap_h = {"Authorization": f"Bearer {tcap.json()['data']['token']}"}
                    input_resp = await client.post(
                        f"/api/share/access/contracts/{tcid}/agent-task/inputs",
                        headers=tcap_h,
                        json={"text": "请优先修复登录"},
                    )
                    assert input_resp.status_code == 200, input_resp.text
                    input_data = input_resp.json()["data"]
                    assert input_data["status"] == "pending"
                    assert input_data["source"] == "share_contract"
                    async with factory() as db:
                        row = await db.get(PaTaskInput, uuid.UUID(input_data["id"]))
                        assert row is not None and row.text == "请优先修复登录"
                        effect = await db.scalar(
                            select(PaEffect).where(
                                PaEffect.dedupe_key == f"input:{input_data['id']}"
                            )
                        )
                        assert effect is not None and effect.kind == "task_input"
            finally:
                app.dependency_overrides.pop(get_relation_db, None)
        finally:
            await engine.dispose()
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin.dispose()

    asyncio.run(run())


def test_share_write_collaboration_routes_registered():
    paths = app.openapi()["paths"]
    assert "get" in paths["/api/share/contracts/{contract_id}/proposals"]
    assert "post" in paths[
        "/api/share/contracts/{contract_id}/proposals/{proposal_id}/resolve"
    ]
    assert "post" in paths[
        "/api/share/access/contracts/{contract_id}/project/proposals"
    ]
    assert "get" in paths[
        "/api/share/access/contracts/{contract_id}/project/proposals"
    ]
    assert "post" in paths[
        "/api/share/access/contracts/{contract_id}/agent-task/inputs"
    ]
