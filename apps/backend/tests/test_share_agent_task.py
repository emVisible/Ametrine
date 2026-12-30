"""PAOS Wave 3E：ShareContract 代理任务（agent_task）只读摘要共享测试。"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone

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
    Database,
    PaAttention,
    PaEvidence,
    PaTask,
    PaTaskReport,
    Role,
    ShareContract,
    Tenant,
    TenantMember,
    User,
)
from src.share.service import ShareContractService


def _with_db(callback):
    schema = f"test_share_agent_task_{uuid.uuid4().hex[:8]}"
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


async def _make_task(
    db,
    owner: User,
    tenant: Tenant,
    *,
    title: str,
    stage: str = "running",
    with_details: bool = False,
):
    task = PaTask(
        id=uuid.uuid4(),
        user_id=owner.id,
        tenant_id=tenant.id,
        title=title,
        goal="SECRET_GOAL 不应泄露",
        context_text="SECRET_CONTEXT_TEXT",
        context_refs=[{"ref": "/Users/secret/context"}],
        project_ref={"root_path": "/Users/secret/project"},
        origin={"source": "amy", "message_excerpt": "SECRET_ORIGIN"},
        meta={"secret": "META_SECRET"},
        stage=stage,
    )
    db.add(task)
    await db.flush()
    if with_details:
        base_time = datetime(2026, 12, 29, tzinfo=timezone.utc)
        db.add_all(
            [
                PaTaskReport(
                    id=uuid.uuid4(),
                    task_id=task.id,
                    state="progress",
                    summary="旧报告",
                    next_action="old",
                    source="worker",
                    created_at=base_time.replace(hour=1),
                ),
                PaTaskReport(
                    id=uuid.uuid4(),
                    task_id=task.id,
                    state="progress",
                    summary="长摘要" * 500,
                    next_action="下一步" * 200,
                    source="worker",
                    created_at=base_time.replace(hour=2),
                ),
                PaTaskReport(
                    id=uuid.uuid4(),
                    task_id=task.id,
                    state="done",
                    summary="ADAPTER_SECRET",
                    next_action="adapter",
                    source="adapter",
                    created_at=base_time.replace(hour=3),
                ),
            ]
        )
        for idx in range(6):
            db.add(
                PaEvidence(
                    id=uuid.uuid4(),
                    task_id=task.id,
                    kind="file",
                    ref=f"/Users/secret/evidence/{idx}.txt",
                    hash=f"hash{idx}",
                    summary=("证据" * 200) if idx == 5 else f"证据 {idx}",
                    meta={"secret": "EVIDENCE_META", "idx": idx},
                    created_at=base_time.replace(minute=idx),
                )
            )
        db.add_all(
            [
                PaAttention(
                    id=uuid.uuid4(),
                    task_id=task.id,
                    user_id=owner.id,
                    kind="approval",
                    human_action="请确认部署" * 100,
                    details={"secret": "ATT_DETAIL"},
                    options=["allow", "deny"],
                    status="pending",
                    created_at=base_time.replace(hour=4),
                ),
                PaAttention(
                    id=uuid.uuid4(),
                    task_id=task.id,
                    user_id=owner.id,
                    kind="question",
                    human_action="目标分支是？",
                    details={"secret": "ATT_DETAIL_2"},
                    options=[],
                    status="pending",
                    created_at=base_time.replace(hour=5),
                ),
                PaAttention(
                    id=uuid.uuid4(),
                    task_id=task.id,
                    user_id=owner.id,
                    kind="approval",
                    human_action="已回答的问题",
                    details={"secret": "ANSWERED_SECRET"},
                    response={"secret": "ATT_RESPONSE_SECRET"},
                    reply_to="secret-reply",
                    status="answered",
                    created_at=base_time.replace(hour=6),
                ),
            ]
        )
    return task


async def _seed(factory):
    async with factory() as db:
        db.add(Role(id=1, name="user"))
        await db.flush()
        owner, t_owner = await _make_actor(db, "owner", role_id=1)
        grantee, t_grantee = await _make_actor(db, "grantee", role_id=1)
        third, t_third = await _make_actor(db, "third", role_id=1)
        task = await _make_task(
            db, owner, t_owner, title="发布检查任务", with_details=True
        )
        second_task = await _make_task(
            db, owner, t_owner, title="第二个任务", stage="queued"
        )
        third_task = await _make_task(
            db, third, t_third, title="第三方任务", stage="queued"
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
            "task": task,
            "second_task": second_task,
            "third_task": third_task,
        }


def _token(user_id: int, tv: int = 0) -> str:
    return jwt.encode(
        {"sub": str(user_id), "tv": int(tv)}, secret_key, algorithm=algorithm
    )


def test_agent_task_contract_lifecycle_access_and_security():
    async def run(factory):
        seed = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, seed["owner"].id)
            grantee = await db.get(User, seed["grantee"].id)
            service = ShareContractService(db)
            task = await db.get(PaTask, seed["task"].id)
            task_id = str(task.id)
            grantee_tid = seed["t_grantee"].id

            base = {
                "grantee_tenant_id": grantee_tid,
                "resource_type": "agent_task",
                "resource_id": task_id,
                "mode": "trusted_local_node",
                "scopes": ["read"],
            }
            for kwargs, expected in [
                ({"mode": "e2ee_space", "wrapped_key": "opaque"}, 422),
                ({"scopes": ["read", "bogus"]}, 422),
                ({"resource_id": "not-a-uuid"}, 422),
                ({"resource_id": str(uuid.uuid4())}, 404),
                ({"resource_id": str(seed["third_task"].id)}, 404),
            ]:
                payload = {**base, **kwargs}
                with pytest.raises(HTTPException) as err:
                    await service.create_contract(owner, **payload)
                assert err.value.status_code == expected, (kwargs, err.value.detail)

            contract = await service.create_contract(owner, **base)
            assert contract["resource_type"] == "agent_task"
            assert contract["resource_id"] == task_id
            assert contract["status"] == "pending"
            assert contract["mode"] == "trusted_local_node"
            assert contract["scopes"] == ["read"]
            assert contract["meta"]["task_title"] == "发布检查任务"
            assert contract["meta"]["task_stage"] == "running"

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
                resource_type="agent_task",
                resource_id=str(seed["second_task"].id),
                mode="trusted_local_node",
                scopes=["read"],
            )
            await service.accept_contract(grantee, contract2["id"])
            cap = await service.issue_capability(grantee, contract["id"])

            result = await service.access_agent_task(cap["token"], contract["id"])
            assert result["contract_id"] == contract["id"]
            assert result["resource_type"] == "agent_task"
            assert result["task"]["id"] == task_id
            assert result["task"]["title"] == "发布检查任务"
            assert result["task"]["stage"] == "running"
            assert result["task"]["created_at"] is not None
            report = result["latest_report"]
            assert report["state"] == "progress"
            assert report["source"] == "worker"
            assert len(report["summary"]) == 1000
            assert len(report["next_action"]) == 300
            assert report["summary"] != "ADAPTER_SECRET"

            evidence = result["evidence"]
            assert len(evidence) == 5
            assert set(evidence[0]) == {"kind", "summary", "hash", "created_at"}
            assert evidence[0]["hash"] == "hash5"
            assert len(evidence[0]["summary"]) == 300
            attention = result["attention"]
            assert len(attention) == 2
            assert set(attention[0]) == {"kind", "human_action", "status", "created_at"}
            assert attention[0]["kind"] == "approval"
            assert len(attention[0]["human_action"]) == 300
            assert attention[1]["kind"] == "question"
            assert all(item["status"] == "pending" for item in attention)
            assert "capabilities" in result and "notice" in result

            dumped = json.dumps(result, ensure_ascii=False)
            for secret in (
                "SECRET_GOAL",
                "SECRET_CONTEXT_TEXT",
                "/Users/secret",
                "META_SECRET",
                "ADAPTER_SECRET",
                "EVIDENCE_META",
                "ATT_DETAIL",
                "ATT_RESPONSE_SECRET",
                "ANSWERED_SECRET",
                "secret-reply",
            ):
                assert secret not in dumped
            assert "details" not in dumped and "ref" not in result["evidence"][0]

            with pytest.raises(HTTPException) as cross:
                await service.access_agent_task(cap["token"], contract2["id"])
            assert cross.value.status_code == 403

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
                await service.access_agent_task(db_cap["token"], db_contract["id"])
            assert wrong_type.value.status_code == 409

            await service.revoke_contract(grantee, contract["id"], reason="done")
            with pytest.raises(HTTPException) as revoked:
                await service.access_agent_task(cap["token"], contract["id"])
            assert revoked.value.status_code in (401, 403)

            contract3 = await service.create_contract(owner, **base)
            await service.accept_contract(grantee, contract3["id"])
            cap3 = await service.issue_capability(grantee, contract3["id"])
            await service.rotate_key(owner, contract3["id"])
            with pytest.raises(HTTPException) as stale:
                await service.access_agent_task(cap3["token"], contract3["id"])
            assert stale.value.status_code in (401, 403)
            cap4 = await service.issue_capability(grantee, contract3["id"])
            await db.delete(task)
            await db.commit()
            with pytest.raises(HTTPException) as deleted:
                await service.access_agent_task(cap4["token"], contract3["id"])
            assert deleted.value.status_code == 404
            with pytest.raises(HTTPException) as deleted_cap:
                await service.issue_capability(grantee, contract3["id"])
            assert deleted_cap.value.status_code == 404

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
                "agent_task_read",
                "revoke",
            } <= set(audits)

    _with_db(run)


def test_agent_task_share_http_api_end_to_end_and_routes():
    schema = f"test_share_task_api_{uuid.uuid4().hex[:8]}"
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
                        "Authorization": f"Bearer {_token(seed['grantee'].id)}"
                    }
                    create = await client.post(
                        "/api/share/contracts",
                        headers=owner_h,
                        json={
                            "grantee_tenant_id": seed["t_grantee"].id,
                            "resource_type": "agent_task",
                            "resource_id": str(seed["task"].id),
                            "mode": "trusted_local_node",
                            "scopes": ["read"],
                        },
                    )
                    assert create.status_code == 200, create.text
                    contract = create.json()["data"]
                    cid = contract["id"]
                    assert contract["resource_type"] == "agent_task"
                    assert contract["meta"]["task_title"] == "发布检查任务"

                    invalid = await client.post(
                        "/api/share/contracts",
                        headers=owner_h,
                        json={
                            "grantee_tenant_id": seed["t_grantee"].id,
                            "resource_type": "agent_task",
                            "resource_id": str(seed["second_task"].id),
                            "mode": "e2ee_space",
                            "wrapped_key": "opaque",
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

                    task_resp = await client.get(
                        f"/api/share/access/contracts/{cid}/agent-task",
                        headers=cap_h,
                    )
                    assert task_resp.status_code == 200, task_resp.text
                    payload = task_resp.json()["data"]
                    assert payload["task"]["title"] == "发布检查任务"
                    assert payload["latest_report"]["state"] == "progress"
                    assert len(payload["evidence"]) == 5
                    assert len(payload["attention"]) == 2
                    assert "SECRET_GOAL" not in task_resp.text
                    assert "/Users/secret" not in task_resp.text

                    assert (
                        await client.get(
                            f"/api/share/access/contracts/{cid}/agent-task",
                            headers=grantee_h,
                        )
                    ).status_code == 401
                    assert (
                        await client.get(
                            f"/api/share/access/contracts/{cid}/agent-task"
                        )
                    ).status_code == 401

                    revoke = await client.post(
                        f"/api/share/contracts/{cid}/revoke",
                        headers=owner_h,
                        json={"reason": "http done"},
                    )
                    assert revoke.status_code == 200
                    after = await client.get(
                        f"/api/share/access/contracts/{cid}/agent-task",
                        headers=cap_h,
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


def test_share_agent_task_route_registered():
    paths = app.openapi()["paths"]
    assert "get" in paths["/api/share/access/contracts/{contract_id}/agent-task"]
