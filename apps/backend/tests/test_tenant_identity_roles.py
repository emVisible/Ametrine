"""P1：个人租户拆分 / 租户角色读写管理 / TenantMember 约束（真实 Postgres schema）。"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.config import postgre_addr
from src.models import (
    Base,
    Database,
    Role,
    Tenant,
    TenantMember,
    User,
    UserDatabasePermission,
)
from src.personal.service import PersonalService
from src.relation.databases.service import DatabaseService
from src.relation.tenants.service import TenantService
from src.user.permissions.service import PermissionService


def _with_db(callback):
    schema = f"test_tenant_roles_{uuid.uuid4().hex[:8]}"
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


async def _mkuser(db, name: str, *, role_id: int = 1, tenant_id=None):
    user = User(
        name=f"{name}-{uuid.uuid4().hex[:6]}",
        password="x",
        role_id=role_id,
        is_active=True,
        token_version=0,
        personal_tenant_id=tenant_id,
        tenant_id=tenant_id,
    )
    db.add(user)
    await db.flush()
    return user


async def _tenant_fixture(db):
    db.add_all([Role(id=1, name="user"), Role(id=2, name="manager"), Role(id=3, name="admin")])
    await db.flush()
    tenant = Tenant(name=f"team-{uuid.uuid4().hex[:6]}", mode="knowledge")
    db.add(tenant)
    await db.flush()
    database = Database(name=f"kb-{uuid.uuid4().hex[:6]}", description="team kb")
    db.add(database)
    await db.flush()
    tenant.database_id = database.id
    owner = await _mkuser(db, "owner", tenant_id=tenant.id)
    admin_member = await _mkuser(db, "admin", tenant_id=tenant.id)
    member = await _mkuser(db, "member", tenant_id=tenant.id)
    outsider = await _mkuser(db, "outsider")
    await db.commit()
    return tenant, database, owner, admin_member, member, outsider


def test_personal_tenant_bootstrap_splits_from_legacy_and_is_idempotent():
    async def run(factory):
        async with factory() as db:
            db.add(Role(id=1, name="user"))
            await db.flush()
            legacy_tenant = Tenant(name=f"personal-{uuid.uuid4().hex[:6]}", mode="personal")
            db.add(legacy_tenant)
            await db.flush()
            legacy_user = await _mkuser(db, "legacy", tenant_id=legacy_tenant.id)
            fresh = await _mkuser(db, "fresh")
            await db.commit()
            service = PersonalService(db)
            assert await service.tenant_id(legacy_user) == legacy_tenant.id

            first = await service.bootstrap(fresh.id)
            assert first["created"] is True
            await db.refresh(fresh)
            assert fresh.personal_tenant_id == first["tenant_id"]
            assert fresh.tenant_id == first["tenant_id"]
            member = (
                await db.execute(
                    select(TenantMember).where(
                        TenantMember.tenant_id == first["tenant_id"],
                        TenantMember.user_id == fresh.id,
                    )
                )
            ).scalar_one_or_none()
            assert member is not None and member.role == "owner"
            assert await service.tenant_id(fresh) == first["tenant_id"]
            again = await service.bootstrap(fresh.id)
            assert again["created"] is False and again["tenant_id"] == first["tenant_id"]

            # 旧的 tenant_id=personal 也回填 personal_tenant_id 且不重复建租户
            legacy_result = await service.bootstrap(legacy_user.id)
            assert legacy_result["created"] is False
            assert legacy_result["tenant_id"] == legacy_tenant.id
            await db.refresh(legacy_user)
            assert legacy_user.personal_tenant_id == legacy_tenant.id

    _with_db(run)


def test_tenant_roles_read_write_manage_and_membership_constraints():
    async def run(factory):
        async with factory() as db:
            tenant, database, owner, admin_member, member, outsider = await _tenant_fixture(db)
            service = TenantService(db, DatabaseService(db))
            assert await service.add_member(tenant.id, owner.id, "owner") == {"message": "已加入租户"}
            assert await service.add_member(tenant.id, admin_member.id, "admin") == {"message": "已加入租户"}
            assert await service.add_member(tenant.id, member.id, "member") == {"message": "已加入租户"}
            with pytest.raises(HTTPException) as bad_role:
                await service.add_member(tenant.id, outsider.id, "superuser")
            assert bad_role.value.status_code == 422
            await db.commit()

            perm = PermissionService(db)
            assert await perm.is_tenant_admin(owner.id, tenant.id) is True
            assert await perm.is_tenant_admin(admin_member.id, tenant.id) is True
            assert await perm.is_tenant_admin(member.id, tenant.id) is False

            for user in (owner, admin_member, member):
                assert await perm.can_read_database(user.id, database.name) is True
            assert await perm.can_read_database(outsider.id, database.name) is False
            assert await perm.can_write_database(owner.id, database.name) is True
            assert await perm.can_write_database(admin_member.id, database.name) is True
            assert await perm.can_write_database(member.id, database.name) is False
            assert await perm.can_manage_database(owner.id, database.name) is True
            assert await perm.can_manage_database(admin_member.id, database.name) is True
            assert await perm.can_manage_database(member.id, database.name) is False

            # 直授权限位规范化 + 目标校验
            with pytest.raises(HTTPException) as no_user:
                await perm.set_database_permission(999999, database.id)
            assert no_user.value.status_code == 404
            with pytest.raises(HTTPException) as no_db:
                await perm.set_database_permission(member.id, 999999)
            assert no_db.value.status_code == 404
            grant = await perm.set_database_permission(
                member.id, database.id, can_read=False, can_write=True, can_manage=False
            )
            assert grant.can_write is True and grant.can_read is True and grant.can_manage is False
            row = (
                await db.execute(
                    select(UserDatabasePermission).where(
                        UserDatabasePermission.user_id == member.id,
                        UserDatabasePermission.database_id == database.id,
                    )
                )
            ).scalar_one()
            assert row.can_read is True and row.can_write is True
            grant_manage = await perm.set_database_permission(
                outsider.id, database.id, can_read=False, can_write=False, can_manage=True
            )
            assert grant_manage.can_read is True and grant_manage.can_write is True and grant_manage.can_manage is True
            assert await perm.can_manage_database(outsider.id, database.name) is True
            assert await perm.can_write_database(outsider.id, database.name) is True
            with pytest.raises(HTTPException) as empty:
                await perm.set_database_permission(
                    outsider.id, database.id, can_read=False, can_write=False, can_manage=False
                )
            assert empty.value.status_code == 422

            # 不能移除最后一名 owner
            with pytest.raises(HTTPException) as last_owner:
                await service.remove_member(tenant.id, owner.id)
            assert last_owner.value.status_code == 400
            # admin_member 已存在 -> 重复添加被拒；先移除再以 owner 加入
            with pytest.raises(HTTPException):
                await service.add_member(tenant.id, admin_member.id, "owner")
            await service.remove_member(tenant.id, admin_member.id)
            await service.add_member(tenant.id, admin_member.id, "owner")
            await db.commit()
            assert await service.remove_member(tenant.id, owner.id) == {"message": "已移出租户"}

    _with_db(run)
