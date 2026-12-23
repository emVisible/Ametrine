"""AuthzService：关系图 / 组 / 过期 / 租户隔离 / break-glass。"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.config import postgre_addr
from src.models import Base, Database, Role, Tenant, TenantMember, User
from src.user.permissions.authz import AuthzService
from src.user.permissions.service import PermissionService, accessible_database_ids


def _with_db(callback):
    schema = f"test_authz_{uuid.uuid4().hex[:8]}"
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


async def _fixture(db):
    db.add_all([Role(id=1, name="user"), Role(id=3, name="admin")])
    await db.flush()
    tenant = Tenant(name=f"team-{uuid.uuid4().hex[:6]}", mode="knowledge")
    other_tenant = Tenant(name=f"other-{uuid.uuid4().hex[:6]}", mode="knowledge")
    db.add_all([tenant, other_tenant])
    await db.flush()
    users = {}
    for key, role_id in (("owner", 1), ("member", 1), ("outsider", 1), ("other_owner", 1), ("admin", 3)):
        user = User(
            name=f"{key}-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=role_id,
            is_active=True,
            token_version=0,
            tenant_id=tenant.id if key != "other_owner" else other_tenant.id,
        )
        db.add(user)
        users[key] = user
    await db.flush()
    db.add(TenantMember(tenant_id=tenant.id, user_id=users["owner"].id, role="owner"))
    db.add(TenantMember(tenant_id=tenant.id, user_id=users["member"].id, role="member"))
    db.add(TenantMember(tenant_id=other_tenant.id, user_id=users["other_owner"].id, role="owner"))
    await db.commit()
    return tenant, other_tenant, users


def test_authz_relation_groups_hierarchy_expiry_and_tenant_isolation():
    async def run(factory):
        async with factory() as db:
            tenant, other_tenant, users = await _fixture(db)
            svc = AuthzService(db)
            owner, member, outsider = users["owner"], users["member"], users["outsider"]

            # 无授权默认拒绝；陌生主体/跨租户也拒绝
            assert await svc.check(
                user_id=member.id, tenant_id=tenant.id,
                resource_type="workspace", resource_id="w1", permission="read",
            ) is False
            assert await svc.check(
                user_id=outsider.id, tenant_id=tenant.id,
                resource_type="workspace", resource_id="w1", permission="read",
            ) is False

            group = await svc.create_group(
                tenant_id=tenant.id, name="analysts", created_by=owner.id
            )
            assert await svc.add_group_member(
                tenant_id=tenant.id, group_id=group.id, user_id=member.id
            ) is True
            assert await svc.add_group_member(
                tenant_id=tenant.id, group_id=group.id, user_id=member.id
            ) is False

            grant = await svc.grant(
                tenant_id=tenant.id,
                resource_type="workspace",
                resource_id="w1",
                relation="write",
                subject_type="group",
                subject_id=group.id,
                created_by=owner.id,
            )
            assert grant.relation == "write"
            # write 蕴含 read，不蕴含 manage
            assert await svc.check(
                user_id=member.id, tenant_id=tenant.id,
                resource_type="workspace", resource_id="w1", permission="read",
            ) is True
            assert await svc.check(
                user_id=member.id, tenant_id=tenant.id,
                resource_type="workspace", resource_id="w1", permission="write",
            ) is True
            assert await svc.check(
                user_id=member.id, tenant_id=tenant.id,
                resource_type="workspace", resource_id="w1", permission="manage",
            ) is False
            assert await svc.check(
                user_id=outsider.id, tenant_id=tenant.id,
                resource_type="workspace", resource_id="w1", permission="read",
            ) is False
            # 跨租户同 resource_id 不泄漏
            assert await svc.check(
                user_id=users["other_owner"].id, tenant_id=other_tenant.id,
                resource_type="workspace", resource_id="w1", permission="read",
            ) is False

            assert await svc.visible_resource_ids(
                user_id=member.id, tenant_id=tenant.id,
                resource_type="workspace", permission="read",
            ) == {"w1"}
            assert await svc.visible_resource_ids(
                user_id=outsider.id, tenant_id=tenant.id,
                resource_type="workspace", permission="read",
            ) == set()
            assert await svc.visible_resource_ids(
                user_id=outsider.id, tenant_id=other_tenant.id,
                resource_type="workspace", permission="read",
            ) == set()

            # 过期授权失效
            expired = await svc.grant(
                tenant_id=tenant.id,
                resource_type="workspace",
                resource_id="w2",
                relation="read",
                subject_type="user",
                subject_id=owner.id,
                expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
            )
            assert expired.relation == "read"
            assert await svc.check(
                user_id=owner.id, tenant_id=tenant.id,
                resource_type="workspace", resource_id="w2", permission="read",
            ) is False
            # 直接用户授权覆盖组撤销
            await svc.grant(
                tenant_id=tenant.id, resource_type="workspace", resource_id="w1",
                relation="read", subject_type="user", subject_id=member.id,
            )
            await svc.remove_group_member(
                tenant_id=tenant.id, group_id=group.id, user_id=member.id
            )
            assert await svc.check(
                user_id=member.id, tenant_id=tenant.id,
                resource_type="workspace", resource_id="w1", permission="write",
            ) is False
            assert await svc.check(
                user_id=member.id, tenant_id=tenant.id,
                resource_type="workspace", resource_id="w1", permission="read",
            ) is True
            removed = await svc.revoke(
                tenant_id=tenant.id, resource_type="workspace", resource_id="w1",
                subject_type="user", subject_id=member.id,
            )
            assert removed >= 1
            assert await svc.check(
                user_id=member.id, tenant_id=tenant.id,
                resource_type="workspace", resource_id="w1", permission="read",
            ) is False

            # 非法参数
            with pytest.raises(HTTPException) as bad_rel:
                await svc.grant(
                    tenant_id=tenant.id, resource_type="workspace", resource_id="w1",
                    relation="superuser", subject_type="user", subject_id=member.id,
                )
            assert bad_rel.value.status_code == 422
            with pytest.raises(HTTPException) as bad_group:
                await svc.add_group_member(
                    tenant_id=other_tenant.id, group_id=group.id, user_id=member.id
                )
            assert bad_group.value.status_code == 404

    _with_db(run)


def test_break_glass_request_approve_expire_and_scope():
    async def run(factory):
        async with factory() as db:
            tenant, _other, users = await _fixture(db)
            svc = AuthzService(db)
            admin, owner, member = users["admin"], users["owner"], users["member"]
            kb = Database(
                name=f"kb-{uuid.uuid4().hex[:6]}", description="", tenant_id=tenant.id
            )
            db.add(kb)
            await db.commit()
            kb1, kb2 = str(kb.id), "999999"

            # 普通用户不能申请
            with pytest.raises(HTTPException) as non_admin:
                await svc.request_break_glass(
                    member, tenant_id=tenant.id, reason="need to debug tenant data"
                )
            assert non_admin.value.status_code == 403
            with pytest.raises(HTTPException) as short_reason:
                await svc.request_break_glass(
                    admin, tenant_id=tenant.id, reason="x"
                )
            assert short_reason.value.status_code == 422

            # 默认没有内容读权限（管理员无自动旁路）
            assert await svc.check(
                user_id=admin.id, tenant_id=tenant.id,
                resource_type="database", resource_id=kb1, permission="read",
            ) is False

            request = await svc.request_break_glass(
                admin,
                tenant_id=tenant.id,
                reason="investigate reported ingestion bug",
                scope_type="database",
                scope_id=kb1,
                duration_minutes=30,
            )
            assert request.status == "pending"
            # 未审批不生效
            assert await svc.active_break_glass(
                user_id=admin.id, tenant_id=tenant.id,
                resource_type="database", resource_id=kb1,
            ) is False
            # 普通成员不能审批；平台管理员身份本身也不能审批该租户的 break-glass
            with pytest.raises(HTTPException) as forbidden:
                await svc.decide_break_glass(str(request.id), member, approve=True)
            assert forbidden.value.status_code == 403
            with pytest.raises(HTTPException) as admin_forbidden:
                await svc.decide_break_glass(str(request.id), admin, approve=True)
            assert admin_forbidden.value.status_code == 403
            approved = await svc.decide_break_glass(
                str(request.id), owner, approve=True, note="ok for 15 min", ttl_minutes=15
            )
            assert approved.status == "approved" and approved.approved_by == owner.id
            assert approved.expires_at is not None
            # 仅批准的范围/读操作生效；write 不生效；其他库不生效
            assert await svc.check(
                user_id=admin.id, tenant_id=tenant.id,
                resource_type="database", resource_id=kb1, permission="read",
            ) is True
            assert await svc.check(
                user_id=admin.id, tenant_id=tenant.id,
                resource_type="database", resource_id=kb1, permission="write",
            ) is False
            assert await svc.check(
                user_id=admin.id, tenant_id=tenant.id,
                resource_type="database", resource_id=kb2, permission="read",
            ) is False
            assert await svc.visible_resource_ids(
                user_id=admin.id, tenant_id=tenant.id,
                resource_type="database", permission="read",
            ) == {kb1}
            # 重复审批被拒
            with pytest.raises(HTTPException) as twice:
                await svc.decide_break_glass(str(request.id), owner, approve=False)
            assert twice.value.status_code == 409
            # 过期失效
            approved.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            await db.commit()
            assert await svc.check(
                user_id=admin.id, tenant_id=tenant.id,
                resource_type="database", resource_id=kb1, permission="read",
            ) is False

            # 租户级批准后 visible 返回 None（不受资源级过滤）
            tenant_req = await svc.request_break_glass(
                admin,
                tenant_id=tenant.id,
                reason="tenant-wide incident review",
                scope_type="tenant",
                duration_minutes=20,
            )
            await svc.decide_break_glass(str(tenant_req.id), owner, approve=True, ttl_minutes=20)
            assert await svc.visible_resource_ids(
                user_id=admin.id, tenant_id=tenant.id,
                resource_type="database", permission="read",
            ) is None

    _with_db(run)


def test_authz_routes_registered():
    from main import app

    paths = app.openapi()["paths"]
    assert "post" in paths["/api/authz/groups"]
    assert "post" in paths["/api/authz/break-glass"]
    assert "post" in paths["/api/authz/break-glass/{request_id}/decide"]
    assert "get" in paths["/api/authz/break-glass"]
    assert "get" in paths["/api/authz/relations"]
    assert "post" in paths["/api/authz/relations"]
    assert "delete" in paths["/api/authz/relations/{relation_id}"]
    assert "patch" in paths["/api/authz/inherit"]


def test_permission_service_admin_no_default_tenant_content_and_break_glass():
    async def run(factory):
        async with factory() as db:
            db.add_all([Role(id=1, name="user"), Role(id=3, name="admin")])
            await db.flush()
            tenant = Tenant(name=f"team-{uuid.uuid4().hex[:6]}", mode="knowledge")
            db.add(tenant)
            await db.flush()
            bound_db = Database(name=f"bound-{uuid.uuid4().hex[:6]}", description="tenant kb")
            unbound_db = Database(name=f"orphan-{uuid.uuid4().hex[:6]}", description="orphan kb")
            db.add_all([bound_db, unbound_db])
            await db.flush()
            tenant.database_id = bound_db.id
            owner = User(name=f"owner-{uuid.uuid4().hex[:6]}", password="x", role_id=1,
                         is_active=True, token_version=0, tenant_id=tenant.id)
            admin = User(name=f"admin-{uuid.uuid4().hex[:6]}", password="x", role_id=3,
                         is_active=True, token_version=0)
            db.add_all([owner, admin])
            await db.flush()
            db.add(TenantMember(tenant_id=tenant.id, user_id=owner.id, role="owner"))
            await db.commit()

            perm = PermissionService(db)
            # 租户 owner 正常读写管理
            assert await perm.can_read_database(owner.id, bound_db.name) is True
            assert await perm.can_write_database(owner.id, bound_db.name) is True
            assert await perm.can_manage_database(owner.id, bound_db.name) is True
            # 平台管理员对租户绑定的知识库没有默认读/写/管理旁路
            assert await perm.can_read_database(admin.id, bound_db.name) is False
            assert await perm.can_write_database(admin.id, bound_db.name) is False
            assert await perm.can_manage_database(admin.id, bound_db.name) is False
            assert await accessible_database_ids(db, admin.id) == {unbound_db.id}
            # 未绑定租户的遗留库仍可由管理员维护（迁移期兼容）
            assert await perm.can_read_database(admin.id, unbound_db.name) is True
            assert await perm.can_manage_database(admin.id, unbound_db.name) is True

            svc = AuthzService(db)
            request = await svc.request_break_glass(
                admin, tenant_id=tenant.id, reason="diagnose tenant ingestion issue",
                scope_type="tenant", duration_minutes=15,
            )
            await svc.decide_break_glass(str(request.id), owner, approve=True, ttl_minutes=15)
            assert await perm.can_read_database(admin.id, bound_db.name) is True
            assert await perm.can_write_database(admin.id, bound_db.name) is False
            assert await perm.can_manage_database(admin.id, bound_db.name) is False
            assert await accessible_database_ids(db, admin.id) == {bound_db.id, unbound_db.id}

    _with_db(run)
