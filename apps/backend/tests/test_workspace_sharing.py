"""Step 2B：工作区共享（workspace relation）与角色访问控制。"""

from __future__ import annotations

import asyncio
import uuid
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.build import service as service_module
from src.build.service import BuildService
from src.config import postgre_addr
from src.models import (
    Base,
    Role,
    Tenant,
    TenantMember,
    User,
)
from src.user.permissions.authz import AuthzService
from src.user.permissions.authz_controller import (
    RelationIn,
    create_relation,
    get_resource_acl,
    list_relations,
)
from src.user.permissions.service import PermissionService


def _with_db(callback):
    schema = f"test_ws_share_{uuid.uuid4().hex[:8]}"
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


def test_workspace_sharing_roles_and_acl_api(tmp_path, monkeypatch):
    root = tmp_path / "host-root"
    repo = root / "repo"
    repo.mkdir(parents=True)
    monkeypatch.setenv("AMETRINE_BUILD_PROJECT_ROOTS", str(tmp_path / "host-root"))
    monkeypatch.setenv("AMETRINE_BUILD_PROJECTS_ROOT", str(root / "managed"))
    monkeypatch.setattr(service_module.activity, "record", _noop_record)
    monkeypatch.setattr(service_module.bindings, "current", lambda role: "")
    monkeypatch.setattr(
        service_module, "enforce_session_limit", lambda user, count: None
    )

    async def run(factory):
        async with factory() as db:
            db.add_all([Role(id=1, name="user"), Role(id=3, name="admin")])
            await db.flush()
            t1 = Tenant(name=f"team-{uuid.uuid4().hex[:6]}", mode="knowledge")
            t2 = Tenant(name=f"other-{uuid.uuid4().hex[:6]}", mode="knowledge")
            db.add_all([t1, t2])
            await db.flush()
            owner = User(
                name=f"owner-{uuid.uuid4().hex[:6]}", password="x", role_id=1,
                is_active=True, token_version=0, tenant_id=t1.id,
            )
            member = User(
                name=f"member-{uuid.uuid4().hex[:6]}", password="x", role_id=1,
                is_active=True, token_version=0, tenant_id=t1.id,
            )
            outsider = User(
                name=f"out-{uuid.uuid4().hex[:6]}", password="x", role_id=1,
                is_active=True, token_version=0, tenant_id=t2.id,
            )
            db.add_all([owner, member, outsider])
            await db.flush()
            db.add(TenantMember(tenant_id=t1.id, user_id=owner.id, role="owner"))
            db.add(TenantMember(tenant_id=t1.id, user_id=member.id, role="member"))
            db.add(TenantMember(tenant_id=t2.id, user_id=outsider.id, role="owner"))
            await db.commit()

            svc = BuildService(db)
            ws = await svc.create_workspace(owner, name="Repo", path=str(repo))
            assert ws.tenant_id == t1.id

            # 默认私有：成员看不到、拿不到；跨租户更不行
            assert await svc.list_workspaces(member) == []
            with pytest.raises(HTTPException) as hidden:
                await svc.get_workspace(member, str(ws.id))
            assert hidden.value.status_code == 404
            with pytest.raises(HTTPException) as outsider_hidden:
                await svc.get_workspace(outsider, str(ws.id))
            assert outsider_hidden.value.status_code == 404

            # 共享只读
            grant = await AuthzService(db).grant(
                tenant_id=t1.id,
                resource_type="workspace",
                resource_id=str(ws.id),
                relation="read",
                subject_type="user",
                subject_id=member.id,
                created_by=owner.id,
            )
            listed = await svc.list_workspaces(member)
            assert [item["id"] for item in listed] == [str(ws.id)]
            assert listed[0]["shared"] is True and listed[0]["access"] == "read"
            assert listed[0]["can_write"] is False and listed[0]["can_manage"] is False
            assert listed[0]["can_delete"] is False
            await svc.get_workspace(member, str(ws.id), permission="read")
            with pytest.raises(HTTPException) as no_write:
                await svc.get_workspace(member, str(ws.id), permission="write")
            assert no_write.value.status_code == 404
            with pytest.raises(HTTPException) as no_session:
                await svc.create_session(member, workspace_id=str(ws.id))
            assert no_session.value.status_code == 404
            # 共享只读工作区：可读/可切换，但 PA 派发被明确拒绝
            from src.pa.service import PaTaskService  # noqa: PLC0415

            pa = PaTaskService(db)
            assert (await pa._resolve_workspace(owner, {"project_id": str(ws.id)})).id == ws.id
            with pytest.raises(HTTPException) as readonly_dispatch:
                await pa._resolve_workspace(member, {"project_id": str(ws.id)})
            assert readonly_dispatch.value.status_code == 403
            assert "只读工作区" in str(readonly_dispatch.value.detail)

            # 用 ACL API 记账/读取：owner 可读 workspace ACL；成员只读无权当管理者
            perm = PermissionService(db)
            authz = AuthzService(db)
            rows = await list_relations(
                resource_type="workspace",
                resource_id=str(ws.id),
                current_user=owner,
                db=db,
                perm_service=perm,
                service=authz,
            )
            assert [row["relation"] for row in rows] == ["read"]
            meta = await get_resource_acl(
                resource_type="workspace",
                resource_id=str(ws.id),
                current_user=owner,
                db=db,
                perm_service=perm,
            )
            assert meta["tenant_id"] == t1.id
            assert meta["inherit_acl"] is None and meta["can_manage"] is True
            with pytest.raises(HTTPException) as not_manager:
                await list_relations(
                    resource_type="workspace",
                    resource_id=str(ws.id),
                    current_user=member,
                    db=db,
                    perm_service=perm,
                    service=authz,
                )
            assert not_manager.value.status_code == 404

            # 升到 write：可新建自己的会话；仍不可把工作区设置/删除
            await AuthzService(db).grant(
                tenant_id=t1.id,
                resource_type="workspace",
                resource_id=str(ws.id),
                relation="write",
                subject_type="user",
                subject_id=member.id,
                created_by=owner.id,
            )
            session = await svc.create_session(member, workspace_id=str(ws.id))
            assert session.workspace_id == ws.id and session.user_id == member.id
            with pytest.raises(HTTPException):
                await svc.update_workspace(member, str(ws.id), name="hacked")
            with pytest.raises(HTTPException):
                await svc.delete_workspace(member, str(ws.id), confirm=True)

            # 升到 manage：可改名称/能力；仍不可删除（仅 owner）
            await AuthzService(db).grant(
                tenant_id=t1.id,
                resource_type="workspace",
                resource_id=str(ws.id),
                relation="manage",
                subject_type="user",
                subject_id=member.id,
                created_by=owner.id,
            )
            renamed = await svc.update_workspace(member, str(ws.id), name="Shared Repo")
            assert renamed.name == "Shared Repo"
            with pytest.raises(HTTPException):
                await svc.delete_workspace(member, str(ws.id), confirm=True)
            # manage 不能通过 ACL API 把任何人/自己提升为 owner（避免越级删除）
            with pytest.raises(HTTPException) as escalate:
                await create_relation(
                    RelationIn(
                        resource_type="workspace",
                        resource_id=str(ws.id),
                        relation="owner",
                        subject_type="user",
                        subject_id=str(member.id),
                    ),
                    current_user=member,
                    db=db,
                    perm_service=PermissionService(db),
                    service=AuthzService(db),
                )
            assert escalate.value.status_code == 403

            # 换活动租户后共享不可见
            member.tenant_id = t2.id
            await db.commit()
            assert await svc.list_workspaces(member) == []
            with pytest.raises(HTTPException):
                await svc.get_workspace(member, str(ws.id))
            member.tenant_id = t1.id
            await db.commit()

            # 撤回授权后立即失效
            revoked = await AuthzService(db).revoke(
                tenant_id=t1.id,
                resource_type="workspace",
                resource_id=str(ws.id),
                subject_type="user",
                subject_id=member.id,
            )
            assert revoked >= 1
            assert await svc.list_workspaces(member) == []
            assert grant.id

            # 属主可删除（owner 快捷路径）
            deleted = await svc.delete_workspace(owner, str(ws.id), confirm=True)
            assert deleted["ok"] is True

    _with_db(run)


def test_workspace_acl_inherit_scope_and_group(monkeypatch, tmp_path):
    root = tmp_path / "host-root"
    repo = root / "repo"
    repo.mkdir(parents=True)
    monkeypatch.setenv("AMETRINE_BUILD_PROJECT_ROOTS", str(tmp_path / "host-root"))
    monkeypatch.setenv("AMETRINE_BUILD_PROJECTS_ROOT", str(root / "managed"))
    monkeypatch.setattr(service_module.activity, "record", _noop_record)

    async def run(factory):
        async with factory() as db:
            db.add(Role(id=1, name="user"))
            await db.flush()
            t = Tenant(name=f"team-{uuid.uuid4().hex[:6]}", mode="knowledge")
            db.add(t)
            await db.flush()
            owner = User(
                name=f"o-{uuid.uuid4().hex[:6]}", password="x", role_id=1,
                is_active=True, token_version=0, tenant_id=t.id,
            )
            mate = User(
                name=f"m-{uuid.uuid4().hex[:6]}", password="x", role_id=1,
                is_active=True, token_version=0, tenant_id=t.id,
            )
            db.add_all([owner, mate])
            await db.flush()
            db.add_all([
                TenantMember(tenant_id=t.id, user_id=owner.id, role="owner"),
                TenantMember(tenant_id=t.id, user_id=mate.id, role="member"),
            ])
            await db.commit()
            svc = BuildService(db)
            ws = await svc.create_workspace(owner, name="Repo", path=str(repo))
            authz = AuthzService(db)
            group = await authz.create_group(
                tenant_id=t.id, name="devs", created_by=owner.id
            )
            await authz.add_group_member(
                tenant_id=t.id, group_id=group.id, user_id=mate.id
            )
            await authz.grant(
                tenant_id=t.id,
                resource_type="workspace",
                resource_id=str(ws.id),
                relation="write",
                subject_type="group",
                subject_id=group.id,
                created_by=owner.id,
            )
            listed = await svc.list_workspaces(mate)
            assert [x["id"] for x in listed] == [str(ws.id)]
            assert listed[0]["access"] == "write" and listed[0]["can_write"] is True
            await authz.remove_group_member(
                tenant_id=t.id, group_id=group.id, user_id=mate.id
            )
            assert await svc.list_workspaces(mate) == []

    _with_db(run)
