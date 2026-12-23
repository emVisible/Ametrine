"""P4：自定义租户角色（能力包）管理与能力边界。"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.authz_policy import (
    CAP_ACL_MANAGE,
    CAP_BREAK_GLASS_APPROVE,
    CAP_KB_MANAGE_ALL,
    CAP_MEMBERS_MANAGE,
    CAP_SHARES_MANAGE,
    CAP_SETTINGS_MANAGE,
    policy_engine,
)
from src.config import postgre_addr
from src.models import Base, Database, Role, Tenant, TenantMember, TenantRole, User
from src.relation.databases.service import DatabaseService
from src.relation.tenants.service import TenantService
from src.share.service import ShareContractService
from src.user.permissions import authz_controller
from src.user.permissions.service import PermissionService


def _with_db(callback):
    schema = f"test_custom_roles_{uuid.uuid4().hex[:8]}"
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


async def _seed(factory):
    async with factory() as db:
        db.add_all([Role(id=1, name="user"), Role(id=3, name="admin")])
        await db.flush()
        tenant = Tenant(name=f"team-{uuid.uuid4().hex[:6]}", mode="knowledge")
        other = Tenant(name=f"other-{uuid.uuid4().hex[:6]}", mode="knowledge")
        db.add_all([tenant, other])
        await db.flush()
        owner = User(
            name=f"owner-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            personal_tenant_id=tenant.id,
            tenant_id=tenant.id,
        )
        member = User(
            name=f"member-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            personal_tenant_id=tenant.id,
            tenant_id=tenant.id,
        )
        db.add_all([owner, member])
        await db.flush()
        db.add_all(
            [
                TenantMember(tenant_id=tenant.id, user_id=owner.id, role="owner"),
                TenantMember(tenant_id=tenant.id, user_id=member.id, role="member"),
            ]
        )
        kb = Database(
            name=f"kb-{uuid.uuid4().hex[:8]}", description="", tenant_id=tenant.id
        )
        db.add(kb)
        await db.commit()
        for row in (tenant, other, owner, member, kb):
            await db.refresh(row)
        return SimpleNamespace(
            tenant=tenant, other=other, owner=owner, member=member, kb=kb
        )


def test_custom_role_capabilities_are_scoped_and_assignment_managed():
    async def run(factory):
        seed = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, seed.owner.id)
            member = await db.get(User, seed.member.id)
            tenants = TenantService(db, DatabaseService(db))

            # 校验：非法能力/内置名/重名均拒绝
            with pytest.raises(HTTPException) as bad_perm:
                await tenants.create_tenant_role(
                    seed.tenant.id, "bad", ["kb.nope"]
                )
            assert bad_perm.value.status_code == 422
            with pytest.raises(HTTPException) as builtin_name:
                await tenants.create_tenant_role(seed.tenant.id, "owner", [])
            assert builtin_name.value.status_code == 422

            role = await tenants.create_tenant_role(
                seed.tenant.id,
                "成员管理员",
                [CAP_MEMBERS_MANAGE],
                created_by=owner.id,
            )
            assert role["builtin"] is False
            assert role["permissions"] == [CAP_MEMBERS_MANAGE]
            with pytest.raises(HTTPException) as dup:
                await tenants.create_tenant_role(
                    seed.tenant.id, "成员管理员", []
                )
            assert dup.value.status_code == 409

            # 不能把别的租户的自定义角色挂到本租户成员上
            foreign_role = await tenants.create_tenant_role(
                seed.other.id, "外部角色", [CAP_KB_MANAGE_ALL]
            )
            with pytest.raises(HTTPException) as foreign:
                await tenants.update_member(
                    seed.tenant.id, member.id, custom_role_id=foreign_role["id"]
                )
            assert foreign.value.status_code == 404

            await tenants.update_member(
                seed.tenant.id, member.id, custom_role_id=role["id"]
            )
            member_rows = await tenants.get_members(
                seed.tenant.id, viewer=owner
            )
            member_row = next(m for m in member_rows if m["user_id"] == member.id)
            assert member_row["custom_role_id"] == role["id"]
            assert member_row["custom_role_name"] == "成员管理员"
            assert member_row["capabilities"] == [CAP_MEMBERS_MANAGE]
            assert "clearance" in member_row

            # 自定义角色只生效被授予的能力：可成员管理，不能 ACL 管理/私有共享/管理库
            perm = PermissionService(db)
            assert await perm.has_tenant_capability(
                member.id, seed.tenant.id, CAP_MEMBERS_MANAGE
            )
            assert not await perm.has_tenant_capability(
                member.id, seed.tenant.id, CAP_ACL_MANAGE
            )
            assert await tenants.get_members(seed.tenant.id, viewer=member)
            with pytest.raises(HTTPException) as no_acl:
                await authz_controller._require_tenant_manager(
                    db, member, seed.tenant.id
                )
            assert no_acl.value.status_code == 403
            with pytest.raises(HTTPException) as no_share:
                await ShareContractService(db)._require_manager(
                    member, seed.tenant.id
                )
            assert no_share.value.status_code == 403
            assert not await perm.can_manage_database(member.id, seed.kb.name)

            # 更新角色能力包后立即生效（下一个请求/服务实例）
            updated = await tenants.update_tenant_role(
                role["id"],
                permissions=[
                    CAP_ACL_MANAGE,
                    CAP_SHARES_MANAGE,
                    CAP_KB_MANAGE_ALL,
                ],
            )
            assert set(updated["permissions"]) == {
                CAP_ACL_MANAGE,
                CAP_SHARES_MANAGE,
                CAP_KB_MANAGE_ALL,
            }
            perm = PermissionService(db)
            await authz_controller._require_tenant_manager(db, member, seed.tenant.id)
            await ShareContractService(db)._require_manager(member, seed.tenant.id)
            assert await perm.can_manage_database(member.id, seed.kb.name)
            assert await perm.has_tenant_capability(
                member.id, seed.tenant.id, CAP_KB_MANAGE_ALL
            )
            assert not await perm.has_tenant_capability(
                member.id, seed.tenant.id, CAP_SETTINGS_MANAGE
            )
            assert not await perm.has_tenant_capability(
                member.id, seed.tenant.id, CAP_BREAK_GLASS_APPROVE
            )

            # 内置角色默认能力固定：owner/admin 全量，member 仅基础成员
            assert policy_engine.capabilities_for("owner") == frozenset(
                policy_engine.capabilities_for("admin")
            )
            assert CAP_BREAK_GLASS_APPROVE in policy_engine.capabilities_for("admin")
            assert policy_engine.capabilities_for("member") == frozenset()
            assert await perm.has_tenant_capability(
                owner.id, seed.tenant.id, CAP_SETTINGS_MANAGE
            )

            # 正在使用的角色不能直接删；解除成员引用后可删
            with pytest.raises(HTTPException) as in_use:
                await tenants.delete_tenant_role(role["id"])
            assert in_use.value.status_code == 409
            await tenants.update_member(
                seed.tenant.id, member.id, custom_role_id=None
            )
            assert await tenants.delete_tenant_role(role["id"]) == {
                "message": "自定义角色已删除"
            }
            roles = await tenants.list_tenant_roles(seed.tenant.id)
            names = [item["name"] for item in roles]
            assert names[:3] == ["owner", "admin", "member"]
            assert "成员管理员" not in names
            for item in roles:
                if item["id"] is not None:
                    assert await db.get(TenantRole, item["id"]) is None

            # 清理：角色删除后成员能力回落为剩余内置角色能力
            member_row = next(
                m
                for m in await tenants.get_members(seed.tenant.id, viewer=owner)
                if m["user_id"] == member.id
            )
            assert member_row["custom_role_id"] is None
            assert member_row["capabilities"] == []

    _with_db(run)


def test_member_role_and_clearance_update_keeps_last_owner_guard():
    async def run(factory):
        seed = await _seed(factory)
        async with factory() as db:
            tenants = TenantService(db, DatabaseService(db))
            with pytest.raises(HTTPException) as last_owner:
                await tenants.update_member(
                    seed.tenant.id, seed.owner.id, role="admin"
                )
            assert last_owner.value.status_code == 400
            with pytest.raises(HTTPException) as bad:
                await tenants.update_member(
                    seed.tenant.id, seed.member.id, clearance="secret"
                )
            assert bad.value.status_code == 422
            await tenants.update_member(
                seed.tenant.id,
                seed.member.id,
                role="owner",
                clearance="restricted",
            )
            updated = await tenants.update_member(
                seed.tenant.id,
                seed.owner.id,
                role="admin",
                clearance="confidential",
            )
            assert updated["role"] == "admin"
            assert updated["clearance"] == "confidential"
            members = await tenants.get_members(seed.tenant.id)
            by_id = {m["user_id"]: m for m in members}
            assert by_id[seed.member.id]["role"] == "owner"
            assert by_id[seed.member.id]["clearance"] == "restricted"
            assert by_id[seed.owner.id]["role"] == "admin"
            with pytest.raises(HTTPException) as last_owner_demote:
                await tenants.update_member(
                    seed.tenant.id, seed.member.id, role="member"
                )
            assert last_owner_demote.value.status_code == 400

    _with_db(run)


def test_custom_role_manager_cannot_escalate_authority():
    """受限能力包（members.manage）不能自我提权、授出更高能力/密级或处置更高权限成员。"""

    async def run(factory):
        seed = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, seed.owner.id)
            tenants = TenantService(db, DatabaseService(db))
            mgr_role = await tenants.create_tenant_role(
                seed.tenant.id,
                "成员管理员",
                [CAP_MEMBERS_MANAGE],
                created_by=owner.id,
            )
            await tenants.update_member(
                seed.tenant.id,
                seed.member.id,
                custom_role_id=mgr_role["id"],
            )
            outsider = User(
                name=f"outsider-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=1,
                is_active=True,
                token_version=0,
            )
            db.add(outsider)
            await db.commit()
            await db.refresh(outsider)
            mgr = await db.get(User, seed.member.id)

            from src.relation.tenants import controller as tenant_controller

            # 控制器必须把当前操作者传给服务：不能把自己/他人升为 owner/admin
            with pytest.raises(HTTPException) as promote_http:
                await tenant_controller.update_member(
                    seed.tenant.id,
                    mgr.id,
                    tenant_controller.MemberUpdateIn(role="owner"),
                    current_user=mgr,
                    service=tenants,
                    perm_service=PermissionService(db),
                )
            assert promote_http.value.status_code == 403
            with pytest.raises(HTTPException) as promote:
                await tenants.update_member(
                    seed.tenant.id, mgr.id, role="admin", actor=mgr
                )
            assert promote.value.status_code == 403

            # 不能抬高自己/他人的 clearance
            with pytest.raises(HTTPException) as raise_clearance:
                await tenants.update_member(
                    seed.tenant.id, mgr.id, clearance="restricted", actor=mgr
                )
            assert raise_clearance.value.status_code == 403
            # 不能操作权限/许可高于自身的 owner
            with pytest.raises(HTTPException) as touch_owner:
                await tenants.update_member(
                    seed.tenant.id, owner.id, role="member", actor=mgr
                )
            assert touch_owner.value.status_code == 403
            with pytest.raises(HTTPException) as remove_owner:
                await tenants.remove_member(seed.tenant.id, owner.id, actor=mgr)
            assert remove_owner.value.status_code == 403

            # 不能创建/赋权/修改超出自身能力范围的角色
            with pytest.raises(HTTPException) as create_role:
                await tenants.create_tenant_role(
                    seed.tenant.id,
                    "全权角色",
                    [CAP_MEMBERS_MANAGE, CAP_ACL_MANAGE],
                    created_by=mgr.id,
                    actor=mgr,
                )
            assert create_role.value.status_code == 403
            acl_role = await tenants.create_tenant_role(
                seed.tenant.id,
                "ACL 管理员",
                [CAP_ACL_MANAGE],
                created_by=owner.id,
            )
            with pytest.raises(HTTPException) as assign_role:
                await tenants.update_member(
                    seed.tenant.id,
                    mgr.id,
                    custom_role_id=acl_role["id"],
                    actor=mgr,
                )
            assert assign_role.value.status_code == 403
            with pytest.raises(HTTPException) as edit_role:
                await tenants.update_tenant_role(
                    mgr_role["id"],
                    permissions=[CAP_MEMBERS_MANAGE, CAP_SHARES_MANAGE],
                    actor=mgr,
                )
            assert edit_role.value.status_code == 403
            with pytest.raises(HTTPException) as delete_high_role:
                await tenants.delete_tenant_role(acl_role["id"], actor=mgr)
            assert delete_high_role.value.status_code == 403

            # 仍可管理权限不高于自身的普通成员（添加/调整/移除），但不能越级授予
            with pytest.raises(HTTPException) as add_owner:
                await tenants.add_member(
                    seed.tenant.id, outsider.id, "owner", actor=mgr
                )
            assert add_owner.value.status_code == 403
            await tenants.add_member(
                seed.tenant.id, outsider.id, "member", actor=mgr
            )
            with pytest.raises(HTTPException) as raise_other:
                await tenants.update_member(
                    seed.tenant.id, outsider.id, clearance="restricted", actor=mgr
                )
            assert raise_other.value.status_code == 403
            with pytest.raises(HTTPException) as promote_other:
                await tenants.update_member(
                    seed.tenant.id, outsider.id, role="admin", actor=mgr
                )
            assert promote_other.value.status_code == 403
            await tenants.remove_member(seed.tenant.id, outsider.id, actor=mgr)

            member_row = await db.get(User, seed.member.id)
            assert member_row.id == mgr.id
            role_row = await db.get(TenantRole, mgr_role["id"])
            assert role_row.permissions == [CAP_MEMBERS_MANAGE]
            member_state = next(
                m
                for m in await tenants.get_members(seed.tenant.id)
                if m["user_id"] == mgr.id
            )
            assert member_state["role"] == "member"
            assert member_state["clearance"] == "internal"
            assert member_state["custom_role_id"] == mgr_role["id"]

    _with_db(run)
