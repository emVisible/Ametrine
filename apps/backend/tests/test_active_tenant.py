"""P1-1 活动租户：tid 声明、切换、成员事实与数据面活动租户作用域。"""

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
    Collection,
    Database,
    Document,
    DocumentChunk,
    PaTask,
    Role,
    Tenant,
    TenantMember,
    User,
)
from src.pa.service import PaTaskService
from src.relation.tenants.service import TenantService
from src.relation.databases.service import DatabaseService
from src.user.auth.controller import (
    SwitchTenantIn,
    list_my_tenants,
    switch_tenant,
)
from src.user.auth.service import (
    AuthService,
    get_current_user,
    resolve_active_tenant_id,
)
from src.user.permissions.authz import AuthzService
from src.user.permissions.service import PermissionService, accessible_database_ids
from src.user.service import UserService


def _with_db(callback):
    schema = f"test_active_tenant_{uuid.uuid4().hex[:8]}"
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


async def _seed(db):
    db.add_all([Role(id=1, name="user"), Role(id=3, name="admin")])
    await db.flush()
    a = Tenant(name=f"personal-{uuid.uuid4().hex[:6]}", mode="personal")
    b = Tenant(name=f"team-{uuid.uuid4().hex[:6]}", mode="knowledge")
    other = Tenant(name=f"other-{uuid.uuid4().hex[:6]}", mode="knowledge")
    db.add_all([a, b, other])
    await db.flush()
    db_a = Database(name=f"kba-{uuid.uuid4().hex[:6]}", description="", tenant_id=a.id)
    db_b = Database(name=f"kbb-{uuid.uuid4().hex[:6]}", description="", tenant_id=b.id)
    db_other = Database(
        name=f"kbo-{uuid.uuid4().hex[:6]}", description="", tenant_id=other.id
    )
    db.add_all([db_a, db_b, db_other])
    await db.flush()
    a.database_id = db_a.id
    b.database_id = db_b.id
    other.database_id = db_other.id
    col_a = Collection(name=f"cola-{uuid.uuid4().hex[:6]}", database_id=db_a.id)
    col_b = Collection(name=f"colb-{uuid.uuid4().hex[:6]}", database_id=db_b.id)
    col_o = Collection(name=f"colo-{uuid.uuid4().hex[:6]}", database_id=db_other.id)
    db.add_all([col_a, col_b, col_o])
    await db.flush()
    doc_b = Document(
        id=uuid.uuid4(), title="b.md", uploader="u", collection_id=col_b.id
    )
    db.add(doc_b)
    await db.flush()
    chunk_b = DocumentChunk(doc_id=doc_b.id, content="team secret", enabled=True)
    db.add(chunk_b)
    user = User(
        name=f"u-{uuid.uuid4().hex[:6]}", password="x", role_id=1,
        is_active=True, token_version=0, tenant_id=a.id,
        personal_tenant_id=a.id,
    )
    admin = User(
        name=f"admin-{uuid.uuid4().hex[:6]}", password="x", role_id=3,
        is_active=True, token_version=0,
    )
    db.add_all([user, admin])
    await db.flush()
    db.add(TenantMember(tenant_id=a.id, user_id=user.id, role="owner"))
    db.add(TenantMember(tenant_id=b.id, user_id=user.id, role="member"))
    await db.commit()
    return {
        "a": a, "b": b, "other": other,
        "db_a": db_a, "db_b": db_b, "db_other": db_other,
        "col_a": col_a, "col_b": col_b, "col_o": col_o,
        "doc_b": doc_b, "chunk_b": chunk_b,
        "user": user, "admin": admin,
    }


def test_active_tenant_claim_switch_and_membership_scope():
    async def run(factory):
        async with factory() as db:
            f = await _seed(db)
            user = await db.get(User, f["user"].id)
            svc = AuthService(db, UserService(db))

            # tid=B 的令牌只在请求上下文中生效，不把内存覆盖写回 user.tenant_id 列
            token_b = svc.create_access_token(
                {"sub": str(user.id), "tv": 0, "tid": f["b"].id}
            )
            resolved = await get_current_user(token_b, user_service=UserService(db))
            assert resolved.tenant_id == f["b"].id
            assert "tenant_id" not in User.__table__.columns

            # 无 tid 令牌回落到个人租户 A
            token_legacy = svc.create_access_token({"sub": str(user.id), "tv": 0})
            resolved_a = await get_current_user(
                token_legacy, user_service=UserService(db)
            )
            assert resolved_a.tenant_id == f["a"].id

            # 非成员 tid 且仍有其它有效成员 → 回落有效默认，不 500/不僵死
            assert await resolve_active_tenant_id(db, user, requested=f["other"].id) == f["a"].id

            # 成员资格失效且无其它有效成员 → 401（不能靠旧 tid 继续）
            solo = User(
                name=f"solo-{uuid.uuid4().hex[:6]}", password="x", role_id=1,
                is_active=True, token_version=0,
            )
            db.add(solo)
            await db.commit()
            with pytest.raises(HTTPException) as revoked:
                await resolve_active_tenant_id(db, solo, requested=999999)
            assert revoked.value.status_code == 401

            # 无双轨遗留回退：无 TenantMember 的账号不能凭旧 tenant_id 获得活动租户
            unassigned = User(
                name=f"unassigned-{uuid.uuid4().hex[:6]}", password="x", role_id=1,
                is_active=True, token_version=0, tenant_id=f["a"].id,
            )
            db.add(unassigned)
            await db.commit()
            assert await resolve_active_tenant_id(db, unassigned) is None
            with pytest.raises(HTTPException) as stale_tid:
                await resolve_active_tenant_id(db, unassigned, requested=f["a"].id)
            assert stale_tid.value.status_code == 401

            # 切换接口：校验成员、切换会话 active 声明、签发带 tid 的新 token
            switched = await switch_tenant(
                SwitchTenantIn(tenant_id=f["b"].id),
                current_user=resolved_a,
                relation_db=db,
                auth_service=svc,
            )
            assert switched["tenant_id"] == f["b"].id
            assert switched["tenant_mode"] == "knowledge"
            from jose import jwt
            from src.config import algorithm, secret_key

            payload = jwt.decode(
                switched["access_token"], key=secret_key, algorithms=[algorithm]
            )
            assert payload["tid"] == f["b"].id
            assert user.tenant_id == f["b"].id
            assert user.personal_tenant_id == f["a"].id
            tenants = await list_my_tenants(current_user=user, relation_db=db)
            assert {t["id"] for t in tenants} == {f["a"].id, f["b"].id}
            assert next(t for t in tenants if t["id"] == f["b"].id)["is_active"] is True
            assert next(t for t in tenants if t["id"] == f["a"].id)["is_active"] is False

            with pytest.raises(HTTPException) as foreign:
                await switch_tenant(
                    SwitchTenantIn(tenant_id=f["other"].id),
                    current_user=resolved_a,
                    relation_db=db,
                    auth_service=svc,
                )
            assert foreign.value.status_code == 403

    _with_db(run)


def test_active_tenant_scopes_acl_and_break_glass_remains_explicit():
    async def run(factory):
        async with factory() as db:
            f = await _seed(db)
            user = await db.get(User, f["user"].id)
            perm = PermissionService(db)
            authz = AuthzService(db)

            # 活动 A：只能读 A 的库/集合；B 虽为成员但不在活动租户下
            user.tenant_id = f["a"].id
            await db.commit()
            assert await perm.can_read_database(user.id, f["db_a"].name) is True
            assert await perm.can_read_database(user.id, f["db_b"].name) is False
            assert await accessible_database_ids(db, user.id) == {f["db_a"].id}
            assert f["col_a"].id in await perm.accessible_collection_ids(user.id)
            assert f["col_b"].id not in await perm.accessible_collection_ids(user.id)
            assert await perm.can_access_document(user.id, f["doc_b"].id) is False
            assert await authz.check(
                user_id=user.id, tenant_id=f["b"].id,
                resource_type="collection", resource_id=str(f["col_b"].id),
                permission="read",
            ) is False

            # 切到 B：反过来 A 不可读，B 正常
            user.tenant_id = f["b"].id
            await db.commit()
            assert await perm.can_read_database(user.id, f["db_b"].name) is True
            assert await perm.can_read_database(user.id, f["db_a"].name) is False
            assert await accessible_database_ids(db, user.id) == {f["db_b"].id}
            assert await perm.can_access_document(user.id, f["doc_b"].id) is True
            assert await perm.can_access_chunk(user.id, f["doc_b"].id, f["chunk_b"].id) is True
            assert f["col_b"].id in await perm.accessible_collection_ids(user.id)
            assert f["col_a"].id not in await perm.accessible_collection_ids(user.id)

            # 活动租户之外的成员授权也需切过去才能用（先给 other 成员资格）
            db.add(
                TenantMember(
                    tenant_id=f["other"].id, user_id=user.id, role="member"
                )
            )
            await db.commit()
            grant = await authz.grant(
                tenant_id=f["other"].id, resource_type="collection",
                resource_id=str(f["col_o"].id), relation="read",
                subject_type="user", subject_id=user.id, created_by=f["admin"].id,
            )
            assert await perm.can_access_collection(user.id, f["col_o"].name) is False
            user.tenant_id = f["other"].id
            await db.commit()
            assert await perm.can_access_collection(user.id, f["col_o"].name) is True
            assert grant.id

            # 平台管理员无成员资格：活动租户外的内容仅通过显式 break-glass 只读
            admin = await db.get(User, f["admin"].id)
            assert await perm.can_read_database(admin.id, f["db_b"].name) is False
            req = await authz.request_break_glass(
                admin, tenant_id=f["b"].id, reason="incident review",
                scope_type="database", scope_id=str(f["db_b"].id),
            )
            # 审批需要该租户 owner/admin；用 user 在 B 仅是 member，应 403
            with pytest.raises(HTTPException) as denied:
                await authz.decide_break_glass(str(req.id), user, approve=True)
            assert denied.value.status_code == 403
            # 提升 B 为 admin 后可审批
            member = (
                await db.execute(
                    select(TenantMember).where(
                        TenantMember.tenant_id == f["b"].id,
                        TenantMember.user_id == user.id,
                    )
                )
            ).scalar_one()
            member.role = "admin"
            await db.commit()
            await authz.decide_break_glass(str(req.id), user, approve=True, ttl_minutes=15)
            assert await perm.can_read_database(admin.id, f["db_b"].name) is True
            assert await perm.can_read_database(admin.id, f["db_a"].name) is False

    _with_db(run)


def test_pa_task_scope_follows_active_tenant():
    async def run(factory):
        async with factory() as db:
            f = await _seed(db)
            user = await db.get(User, f["user"].id)
            task_a = PaTask(
                user_id=user.id, tenant_id=f["a"].id, title="A task", goal="a"
            )
            task_b = PaTask(
                user_id=user.id, tenant_id=f["b"].id, title="B task", goal="b"
            )
            db.add_all([task_a, task_b])
            await db.commit()
            service = PaTaskService(db)
            user.tenant_id = f["b"].id
            await db.commit()
            assert (await service._load_task(user, str(task_b.id))).id == task_b.id
            with pytest.raises(HTTPException) as hidden:
                await service._load_task(user, str(task_a.id))
            assert hidden.value.status_code == 404
            listed = await service.list_tasks(user, limit=20)
            ids = {item["id"] for item in listed.get("items", listed.get("tasks", []))}
            assert str(task_b.id) in ids and str(task_a.id) not in ids
            user.tenant_id = f["a"].id
            await db.commit()
            listed_a = await service.list_tasks(user, limit=20)
            ids_a = {
                item["id"]
                for item in listed_a.get("items", listed_a.get("tasks", []))
            }
            assert str(task_a.id) in ids_a and str(task_b.id) not in ids_a

    _with_db(run)


def test_build_grant_binds_session_tenant_and_rejects_revoked_member():
    async def run(factory):
        async with factory() as db:
            f = await _seed(db)
            user = await db.get(User, f["user"].id)
            from src.user.auth.service import bind_grant_tenant

            await bind_grant_tenant(db, user, f["b"].id)
            assert user.tenant_id == f["b"].id
            from src.rls import reset_rls_context

            reset_rls_context()
            async with factory() as db2:
                fresh = await db2.get(User, user.id)
                # 新会话未激活时默认回落个人租户，证明活动租户未写回用户表
                assert fresh.tenant_id == f["a"].id
            with pytest.raises(HTTPException) as denied:
                await bind_grant_tenant(db, user, f["other"].id)
            assert denied.value.status_code == 403

    _with_db(run)


def test_active_tenant_routes_registered():
    from main import app

    paths = app.openapi()["paths"]
    assert "get" in paths["/api/tenants"]
    assert "post" in paths["/api/switch-tenant"]


def test_add_remove_member_does_not_hijack_active_tenant():
    async def run(factory):
        async with factory() as db:
            f = await _seed(db)
            user = await db.get(User, f["user"].id)
            service = TenantService(db, DatabaseService(db))
            # 活动租户不落库；移出 B 后成员事实只剩 A，下一次解析回落个人租户 A
            user.tenant_id = f["b"].id
            await db.commit()
            await service.remove_member(f["b"].id, user.id)
            assert await resolve_active_tenant_id(db, user) == f["a"].id
            # 重新加入 B 不改变默认回落 A
            await service.add_member(f["b"].id, user.id, "member")
            assert await resolve_active_tenant_id(db, user) == f["a"].id
            member = (
                await db.execute(
                    select(TenantMember).where(
                        TenantMember.tenant_id == f["b"].id,
                        TenantMember.user_id == user.id,
                    )
                )
            ).scalar_one()
            assert member.role == "member"

    _with_db(run)
