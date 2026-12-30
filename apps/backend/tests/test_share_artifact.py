"""PAOS Wave 3C：ShareContract 产物（artifact）共享与能力令牌访问测试。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.config import postgre_addr
from src.models import (
    Artifact,
    Base,
    BuildSession,
    BuildWorkspace,
    Database,
    Role,
    ShareContract,
    Tenant,
    TenantMember,
    User,
    PluginAudit,
)
from src.share.service import ShareContractService


def _with_db(callback):
    schema = f"test_share_artifact_{uuid.uuid4().hex[:8]}"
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


async def _seed_artifact(factory, tmp_path: Path):
    ws_root = tmp_path / "workspace"
    out_dir = ws_root / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    content = "artifact content: 报告 π\n".encode("utf-8")
    file_path = out_dir / "report.md"
    file_path.write_bytes(content)
    second_path = out_dir / "second.txt"
    second_bytes = b"second artifact"
    second_path.write_bytes(second_bytes)

    async with factory() as db:
        db.add(Role(id=1, name="user"))
        await db.flush()
        t_owner = Tenant(name=f"owner-{uuid.uuid4().hex[:6]}", mode="knowledge")
        t_grantee = Tenant(name=f"grantee-{uuid.uuid4().hex[:6]}", mode="knowledge")
        db.add_all([t_owner, t_grantee])
        await db.flush()
        owner = User(
            name=f"owner-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            personal_tenant_id=t_owner.id,
        )
        grantee = User(
            name=f"grantee-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            personal_tenant_id=t_grantee.id,
        )
        db.add_all([owner, grantee])
        await db.flush()
        db.add_all(
            [
                TenantMember(tenant_id=t_owner.id, user_id=owner.id, role="owner"),
                TenantMember(tenant_id=t_grantee.id, user_id=grantee.id, role="owner"),
            ]
        )
        workspace = BuildWorkspace(
            id=uuid.uuid4(),
            tenant_id=t_owner.id,
            user_id=owner.id,
            name="Artifact Workspace",
            path=str(ws_root),
            root_path=str(ws_root),
            slug=f"art-{uuid.uuid4().hex[:6]}",
            capabilities={},
            meta={"managed": True},
        )
        db.add(workspace)
        await db.flush()
        session = BuildSession(
            id=uuid.uuid4(),
            workspace_id=workspace.id,
            tenant_id=t_owner.id,
            user_id=owner.id,
            title="artifact session",
            kind="build",
            status="idle",
        )
        db.add(session)
        await db.flush()
        artifact = Artifact(
            id=uuid.uuid4(),
            session_id=session.id,
            workspace_id=workspace.id,
            tenant_id=t_owner.id,
            user_id=owner.id,
            path="out/report.md",
            title="报告产物",
            kind="file",
            size=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
        )
        second = Artifact(
            id=uuid.uuid4(),
            session_id=session.id,
            workspace_id=workspace.id,
            tenant_id=t_owner.id,
            user_id=owner.id,
            path="out/second.txt",
            title="第二个产物",
            kind="file",
            size=len(second_bytes),
            sha256=hashlib.sha256(second_bytes).hexdigest(),
        )
        db.add_all([artifact, second])
        await db.commit()
        await db.refresh(owner)
        await db.refresh(grantee)
        return {
            "owner": owner,
            "grantee": grantee,
            "owner_tenant": t_owner,
            "grantee_tenant": t_grantee,
            "workspace": workspace,
            "session": session,
            "artifact": artifact,
            "second": second,
            "content": content,
            "second_content": second_bytes,
            "ws_root": ws_root,
        }


def test_artifact_contract_lifecycle_access_and_security(tmp_path):
    async def run(factory):
        seed = await _seed_artifact(factory, tmp_path)
        async with factory() as db:
            owner = await db.get(User, seed["owner"].id)
            grantee = await db.get(User, seed["grantee"].id)
            service = ShareContractService(db)
            artifact_id = str(seed["artifact"].id)

            # invalid requests: e2ee / write / missing artifact / wrong tenant
            for kwargs, expected in [
                ({"mode": "e2ee_space", "wrapped_key": "opaque"}, 422),
                ({"scopes": ["read", "write"]}, 422),
                ({"resource_id": str(uuid.uuid4())}, 404),
            ]:
                payload = {
                    "grantee_tenant_id": seed["grantee_tenant"].id,
                    "resource_type": "artifact",
                    "resource_id": artifact_id,
                    "mode": "trusted_local_node",
                    "scopes": ["read"],
                }
                payload.update(kwargs)
                with pytest.raises(HTTPException) as err:
                    await service.create_contract(owner, **payload)
                assert err.value.status_code == expected, (kwargs, err.value.detail)

            contract = await service.create_contract(
                owner,
                grantee_tenant_id=seed["grantee_tenant"].id,
                resource_type="artifact",
                resource_id=artifact_id,
                mode="trusted_local_node",
                scopes=["read"],
            )
            assert contract["resource_type"] == "artifact"
            assert contract["resource_id"] == artifact_id
            assert contract["status"] == "pending"
            assert contract["meta"]["artifact_title"] == "报告产物"
            assert contract["meta"]["artifact_sha256"] == seed["artifact"].sha256
            assert contract["meta"]["workspace_id"] == str(seed["workspace"].id)

            with pytest.raises(HTTPException) as dup:
                await service.create_contract(
                    owner,
                    grantee_tenant_id=seed["grantee_tenant"].id,
                    resource_type="artifact",
                    resource_id=artifact_id,
                    mode="trusted_local_node",
                    scopes=["read"],
                )
            assert dup.value.status_code == 409

            with pytest.raises(HTTPException) as pending_cap:
                await service.issue_capability(grantee, contract["id"])
            assert pending_cap.value.status_code == 409

            accepted = await service.accept_contract(grantee, contract["id"])
            assert accepted["status"] == "active"
            contract2 = await service.create_contract(
                owner,
                grantee_tenant_id=seed["grantee_tenant"].id,
                resource_type="artifact",
                resource_id=str(seed["second"].id),
                mode="trusted_local_node",
                scopes=["read"],
            )
            await service.accept_contract(grantee, contract2["id"])
            # Both accepts bump grantee acl_epoch, so issue the shared capability after them.
            cap = await service.issue_capability(grantee, contract["id"])

            meta = await service.access_artifact(cap["token"], contract["id"])
            assert meta["resource_type"] == "artifact"
            assert meta["artifact"]["id"] == artifact_id
            assert meta["artifact"]["title"] == "报告产物"
            assert meta["artifact"]["path"] == "out/report.md"
            assert meta["artifact"]["size"] == len(seed["content"])
            assert meta["artifact"]["sha256"] == seed["artifact"].sha256
            assert meta["content_endpoint"].endswith(
                f"/api/share/access/contracts/{contract['id']}/artifact/content"
            )
            assert str(seed["ws_root"]) not in json.dumps(meta)

            path, artifact_row = await service.access_artifact_content(
                cap["token"], contract["id"]
            )
            assert artifact_row.id == seed["artifact"].id
            assert path.read_bytes() == seed["content"]

            # key fetch works for artifact contract too (generic share capability)
            key = await service.access_key(cap["token"], contract["id"])
            assert key["resource_type"] == "artifact"
            assert key["key_version"] == 1

            # second artifact contract: cross-contract capability token is rejected
            for call in (service.access_artifact, service.access_artifact_content):
                with pytest.raises(HTTPException) as cross:
                    await call(cap["token"], contract2["id"])
                assert cross.value.status_code == 403

            # path traversal / symlink is rejected by workspace file resolver
            art = await db.get(Artifact, seed["artifact"].id)
            original_path = art.path
            art.path = "../outside.txt"
            await db.commit()
            with pytest.raises(HTTPException) as traversal:
                await service.access_artifact_content(cap["token"], contract["id"])
            assert traversal.value.status_code == 422
            art.path = original_path
            await db.commit()

            # revoked contract blocks immediately
            await service.revoke_contract(grantee, contract["id"], reason="done")
            for call in (service.access_artifact, service.access_artifact_content):
                with pytest.raises(HTTPException) as revoked:
                    await call(cap["token"], contract["id"])
                assert revoked.value.status_code in (401, 403)

            # re-issue for a fresh contract, drop key rotation and deletion behavior
            contract3 = await service.create_contract(
                owner,
                grantee_tenant_id=seed["grantee_tenant"].id,
                resource_type="artifact",
                resource_id=artifact_id,
                mode="trusted_local_node",
                scopes=["read"],
            )
            await service.accept_contract(grantee, contract3["id"])
            cap3 = await service.issue_capability(grantee, contract3["id"])
            await service.rotate_key(owner, contract3["id"])
            with pytest.raises(HTTPException) as stale:
                await service.access_artifact(cap3["token"], contract3["id"])
            assert stale.value.status_code in (401, 403)
            cap4 = await service.issue_capability(grantee, contract3["id"])
            art.deleted_at = datetime.now(timezone.utc)
            await db.commit()
            with pytest.raises(HTTPException) as gone:
                await service.access_artifact(cap4["token"], contract3["id"])
            assert gone.value.status_code == 404

            # existing database sharing behavior remains intact
            db_owner = Database(
                name=f"kb-{uuid.uuid4().hex[:6]}",
                description="owner",
                tenant_id=seed["owner_tenant"].id,
                is_active=True,
            )
            db.add(db_owner)
            await db.commit()
            await db.refresh(db_owner)
            db_contract = await service.create_contract(
                owner,
                grantee_tenant_id=seed["grantee_tenant"].id,
                resource_type="database",
                resource_id=str(db_owner.id),
                mode="trusted_local_node",
                scopes=["read"],
            )
            assert db_contract["resource_type"] == "database"

            audits = (
                await db.execute(
                    text(
                        "select action from plugin_audit where target = :cid"
                    ),
                    {"cid": contract["id"]},
                )
            ).scalars().all()
            assert {"create", "accept", "capability_issue", "artifact_metadata", "artifact_content_fetch", "revoke"} <= set(audits)

    _with_db(run)
