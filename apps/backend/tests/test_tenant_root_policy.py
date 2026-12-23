"""Step 2A：租户允许根策略 + 租户/用户托管命名空间 + 工作区租户范围。"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.build import capabilities, lock, root_policy
from src.build import service as service_module
from src.build.service import BuildService
from src.config import postgre_addr
from src.models import (
    Base,
    BuildWorkspace,
    PluginAudit,
    Role,
    Tenant,
    TenantMember,
    User,
)


def _with_db(callback):
    schema = f"test_root_policy_{uuid.uuid4().hex[:8]}"
    base = make_url(postgre_addr)
    admin = create_async_engine(base, poolclass=None)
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


async def _noop_record(**kwargs):
    return None


@pytest.fixture
def roots_env(tmp_path, monkeypatch):
    server = tmp_path / "host-root"
    server.mkdir()
    managed = server / "managed"
    monkeypatch.setenv("AMETRINE_BUILD_PROJECT_ROOTS", str(server))
    monkeypatch.setenv("AMETRINE_BUILD_PROJECTS_ROOT", str(managed))
    return server, managed


def test_normalize_tenant_roots(roots_env, tmp_path):
    server, managed = roots_env
    project = server / "projects"
    project.mkdir()
    sub = project / "a"
    sub.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (managed / "not-selectable").mkdir(parents=True, exist_ok=True)

    assert root_policy.normalize_tenant_roots(None) is None
    assert root_policy.normalize_tenant_roots([]) == []
    assert root_policy.normalize_tenant_roots([str(project), str(sub), str(project)]) == sorted(
        [str(project.resolve()), str(sub.resolve())]
    )
    with pytest.raises(ValueError, match="不在服务端共享根白名单"):
        root_policy.normalize_tenant_roots([str(outside)])
    with pytest.raises(ValueError, match="托管项目根"):
        root_policy.normalize_tenant_roots([str(managed / "not-selectable")])
    with pytest.raises(ValueError, match="绝对路径"):
        root_policy.normalize_tenant_roots(["relative/path"])
    with pytest.raises(ValueError, match="不存在"):
        root_policy.normalize_tenant_roots([str(server / "missing")])
    with pytest.raises(ValueError, match="最多"):
        root_policy.normalize_tenant_roots([str(project)] * 21)


def test_allowed_roots_for_user_with_tenant_policy(roots_env):
    server, managed = roots_env
    project = server / "projects"
    project.mkdir()
    own = (managed / "u7" / "t3").resolve()
    assert lock.allowed_roots_for_user(7, tenant_id=3, tenant_roots=None) == [
        server.resolve(),
        own,
    ]
    assert own.is_dir()
    assert lock.allowed_roots_for_user(7, tenant_id=3, tenant_roots=[]) == [own]
    assert lock.allowed_roots_for_user(
        7, tenant_id=3, tenant_roots=[str(project)]
    ) == [project.resolve(), own]
    # 无租户上下文的遗留命名空间仍是 u{user}
    legacy = (managed / "u7").resolve()
    assert lock.allowed_roots_for_user(7) == [server.resolve(), legacy]


def test_set_tenant_policy_audits_and_epoch(roots_env):
    server, managed = roots_env
    project = server / "projects"
    project.mkdir()
    sub = project / "team"
    sub.mkdir()

    async def run(factory):
        async with factory() as db:
            db.add_all([Role(id=1, name="user"), Role(id=3, name="admin")])
            await db.flush()
            tenant = Tenant(name=f"t-{uuid.uuid4().hex[:6]}", mode="knowledge")
            db.add(tenant)
            await db.flush()
            actor = User(
                name=f"owner-{uuid.uuid4().hex[:6]}", password="x", role_id=1,
                is_active=True, token_version=0, tenant_id=tenant.id,
            )
            db.add(actor)
            await db.flush()
            db.add(TenantMember(tenant_id=tenant.id, user_id=actor.id, role="owner"))
            await db.commit()
            epoch0 = tenant.acl_epoch

            payload = await root_policy.set_tenant_policy(
                db, tenant, [str(sub)], actor
            )
            assert payload["allowed_roots"] == [str(sub.resolve())]
            assert payload["inherit_server_roots"] is False
            assert payload["server_roots"] == [str(server.resolve())]
            assert payload["managed_root"] == str(managed.resolve())
            await db.refresh(tenant)
            assert tenant.allowed_roots == [str(sub.resolve())]
            assert tenant.acl_epoch > epoch0
            audit = (
                await db.execute(
                    select(PluginAudit).where(
                        PluginAudit.action == "tenant_root_policy"
                    )
                )
            ).scalar_one()
            assert audit.target == str(tenant.id)
            assert audit.detail["before"] is None
            assert audit.detail["after"] == [str(sub.resolve())]

            inherited = await root_policy.set_tenant_policy(db, tenant, None, actor)
            assert inherited["allowed_roots"] is None
            assert inherited["inherit_server_roots"] is True
            with pytest.raises(HTTPException) as bad:
                await root_policy.set_tenant_policy(
                    db, tenant, [str(server / "missing")], actor
                )
            assert bad.value.status_code == 422

    _with_db(run)


def test_workspace_tenant_namespace_and_policy_enforced(roots_env, monkeypatch):
    from src.build import service as service_module

    server, managed = roots_env
    monkeypatch.setattr(service_module.activity, "record", _noop_record)
    allowed_project = server / "allowed"
    allowed_project.mkdir()
    blocked_project = server / "blocked"
    blocked_project.mkdir()
    sub_allowed = allowed_project / "repo"
    sub_allowed.mkdir()

    async def run(factory):
        async with factory() as db:
            db.add_all([Role(id=1, name="user"), Role(id=3, name="admin")])
            await db.flush()
            t1 = Tenant(
                name=f"t1-{uuid.uuid4().hex[:6]}", mode="personal",
                allowed_roots=[str(allowed_project)],
            )
            t2 = Tenant(
                name=f"t2-{uuid.uuid4().hex[:6]}", mode="knowledge",
                allowed_roots=[str(allowed_project)],
            )
            db.add_all([t1, t2])
            await db.flush()
            user = User(
                name=f"u-{uuid.uuid4().hex[:6]}", password="x", role_id=1,
                is_active=True, token_version=0, tenant_id=t1.id,
                personal_tenant_id=t1.id,
            )
            db.add(user)
            await db.flush()
            db.add(TenantMember(tenant_id=t1.id, user_id=user.id, role="owner"))
            db.add(TenantMember(tenant_id=t2.id, user_id=user.id, role="member"))
            await db.commit()

            svc = BuildService(db)
            # 同用户在两个租户可建同名 slug，托管路径按租户隔离
            w1 = await svc.create_workspace(user, name="Same", slug="same")
            assert w1.tenant_id == t1.id
            assert w1.path == str((managed / f"u{user.id}" / f"t{t1.id}" / "same").resolve())
            user.tenant_id = t2.id
            await db.commit()
            w2 = await svc.create_workspace(user, name="Same", slug="same")
            assert w2.tenant_id == t2.id
            assert w2.path != w1.path
            assert w2.path == str((managed / f"u{user.id}" / f"t{t2.id}" / "same").resolve())

            # 租户允许根内可绑定；根策略外拒绝
            bound = await svc.create_workspace(
                user, name="Repo", path=str(sub_allowed)
            )
            assert bound.tenant_id == t2.id
            with pytest.raises(HTTPException) as denied:
                await svc.create_workspace(
                    user, name="Blocked", path=str(blocked_project)
                )
            assert denied.value.status_code == 422

            # 活动租户切换后列表只返回当前租户的工作区
            listed_t2 = [row["id"] for row in await svc.list_workspaces(user)]
            assert str(w2.id) in listed_t2 and str(bound.id) in listed_t2
            assert str(w1.id) not in listed_t2
            with pytest.raises(HTTPException) as wrong_tenant:
                await svc.get_workspace(user, str(w1.id))
            assert wrong_tenant.value.status_code == 404
            user.tenant_id = t1.id
            await db.commit()
            listed_t1 = [row["id"] for row in await svc.list_workspaces(user)]
            assert listed_t1 == [str(w1.id)]

            # tenant_roots=[] 时仅托管命名空间；共享根绑定被拒
            t1.allowed_roots = []
            await db.commit()
            with pytest.raises(HTTPException) as only_managed:
                await svc.create_workspace(
                    user, name="Repo2", path=str(sub_allowed)
                )
            assert only_managed.value.status_code == 422

            # capabilities 的 extra_read_roots 也按租户策略校验
            t1.allowed_roots = [str(allowed_project)]
            await db.commit()
            with pytest.raises(HTTPException) as bad_extra:
                await svc.update_workspace(
                    user, str(w1.id),
                    capabilities_raw={"extra_read_roots": [str(blocked_project)]},
                    confirm=True,
                )
            assert bad_extra.value.status_code == 422
            updated = await svc.update_workspace(
                user, str(w1.id),
                capabilities_raw={"extra_read_roots": [str(sub_allowed)]},
                confirm=True,
            )
            assert updated.capabilities["extra_read_roots"] == [str(sub_allowed.resolve())]

    _with_db(run)


def test_root_policy_routes_registered():
    from main import app

    paths = app.openapi()["paths"]
    assert "get" in paths["/api/relation/tenant/{tenant_id}/root-policy"]
    assert "put" in paths["/api/relation/tenant/{tenant_id}/root-policy"]
