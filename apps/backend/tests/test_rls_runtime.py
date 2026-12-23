"""受限应用角色下的 RLS 运行态：事务上下文注入、请求认证绑定与系统 bypass。"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from jose import jwt
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from main import app
from src.client import get_relation_db
from src.config import algorithm, postgre_addr, secret_key
from src.models import (
    AuthzRelation,
    Base,
    BuildWorkspace,
    Role,
    Tenant,
    TenantMember,
    User,
)
from src.rls import (
    activate_rls_tenant,
    current_rls_context,
    reset_rls_context,
    restore_rls_context,
    rls_bypass,
    rls_scope,
    set_rls_context,
)


def _token(user_id: int, tv: int = 0, tid: int | None = None) -> str:
    payload = {"sub": str(user_id), "tv": int(tv)}
    if tid is not None:
        payload["tid"] = int(tid)
    return jwt.encode(payload, secret_key, algorithm=algorithm)


def _role_url(role_name: str, schema: str | None = None) -> str:
    base = make_url(postgre_addr)
    return str(base.set(username=role_name))


def _with_rls_env(callback):
    schema = f"test_rls_rt_{uuid.uuid4().hex[:8]}"
    role = f"rls_app_{uuid.uuid4().hex[:8]}"
    base = make_url(postgre_addr)
    admin = create_async_engine(base)
    admin_schema = create_async_engine(
        base,
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
    )
    admin_factory = async_sessionmaker(admin_schema, expire_on_commit=False)
    app_engine = None

    async def run():
        nonlocal app_engine
        async with admin.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            await conn.execute(text(f'CREATE ROLE "{role}" LOGIN NOSUPERUSER NOBYPASSRLS'))
        try:
            async with admin_schema.begin() as conn:
                await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
                await conn.run_sync(
                    lambda sync_conn: Base.metadata.create_all(
                        sync_conn, checkfirst=False
                    )
                )
                for table in ("build_workspace", "authz_relation"):
                    for stmt in (
                        f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY",
                        f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY",
                        f"CREATE POLICY tenant_isolation ON {table} FOR ALL "
                        "USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::int "
                        "OR current_setting('app.bypass_tenant_rls', true) = 'on') "
                        "WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::int "
                        "OR current_setting('app.bypass_tenant_rls', true) = 'on')",
                    ):
                        await conn.execute(text(stmt))
            async with admin.begin() as conn:
                await conn.execute(text(f'GRANT USAGE ON SCHEMA "{schema}" TO "{role}"'))
                tables = (
                    await conn.execute(
                        text(
                            "SELECT tablename FROM pg_tables WHERE schemaname = :s"
                        ),
                        {"s": schema},
                    )
                ).scalars().all()
                for table in tables:
                    await conn.execute(
                        text(
                            f'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE "{schema}"."{table}" TO "{role}"'
                        )
                    )
                seqs = (
                    await conn.execute(
                        text(
                            "SELECT sequencename FROM pg_sequences WHERE schemaname = :s"
                        ),
                        {"s": schema},
                    )
                ).scalars().all()
                for seq in seqs:
                    await conn.execute(
                        text(
                            f'GRANT USAGE, SELECT ON SEQUENCE "{schema}"."{seq}" TO "{role}"'
                        )
                    )
            app_engine = create_async_engine(
                _role_url(role),
                poolclass=NullPool,
                connect_args={"server_settings": {"search_path": f"{schema},public"}},
            )
            app_factory = async_sessionmaker(app_engine, expire_on_commit=False)
            return await callback(
                SimpleNamespace(
                    schema=schema,
                    role=role,
                    admin=admin,
                    admin_schema=admin_schema,
                    admin_factory=admin_factory,
                    app_engine=app_engine,
                    app_factory=app_factory,
                )
            )
        finally:
            if app_engine is not None:
                await app_engine.dispose()
            await admin_schema.dispose()
            try:
                async with admin.begin() as conn:
                    await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            finally:
                async with admin.begin() as conn:
                    await conn.execute(text(f'DROP ROLE IF EXISTS "{role}"'))
            await admin.dispose()

    return asyncio.run(run())


async def _seed_rls(env):
    async with env.admin_factory() as db:
        db.add_all([Role(id=1, name="user"), Role(id=3, name="admin")])
        await db.flush()
        t1 = Tenant(name=f"t1-{uuid.uuid4().hex[:6]}", mode="knowledge")
        t2 = Tenant(name=f"t2-{uuid.uuid4().hex[:6]}", mode="knowledge")
        db.add_all([t1, t2])
        await db.flush()
        u1 = User(
            name=f"u1-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            tenant_id=t1.id,
        )
        u2 = User(
            name=f"u2-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            tenant_id=t2.id,
        )
        db.add_all([u1, u2])
        await db.flush()
        db.add_all(
            [
                TenantMember(tenant_id=t1.id, user_id=u1.id, role="owner"),
                TenantMember(tenant_id=t2.id, user_id=u2.id, role="owner"),
            ]
        )
        w1 = BuildWorkspace(
            user_id=u1.id,
            tenant_id=t1.id,
            name="w1",
            path=f"/tmp/{uuid.uuid4()}",
            root_path=f"/tmp/{uuid.uuid4()}",
            slug="w1",
        )
        w2 = BuildWorkspace(
            user_id=u2.id,
            tenant_id=t2.id,
            name="w2",
            path=f"/tmp/{uuid.uuid4()}",
            root_path=f"/tmp/{uuid.uuid4()}",
            slug="w2",
        )
        db.add_all([w1, w2])
        r1 = AuthzRelation(
            tenant_id=t1.id,
            resource_type="workspace",
            resource_id=str(w1.id),
            relation="read",
            subject_type="user",
            subject_id=str(u2.id),
        )
        r2 = AuthzRelation(
            tenant_id=t2.id,
            resource_type="workspace",
            resource_id=str(w2.id),
            relation="read",
            subject_type="user",
            subject_id=str(u1.id),
        )
        db.add_all([r1, r2])
        await db.commit()
        for row in (t1, t2, u1, u2, w1, w2):
            await db.refresh(row)
        return SimpleNamespace(
            t1=t1, t2=t2, u1=u1, u2=u2, w1=w1, w2=w2, r1=r1, r2=r2
        )


def test_rls_context_bound_per_transaction_and_bypass_scope():
    async def run(env):
        seed = await _seed_rls(env)
        app_factory = env.app_factory

        # 没有租户上下文：两张试点表都不可见、不可写
        async with app_factory() as db:
            assert (await db.execute(select(BuildWorkspace))).scalars().all() == []
            assert (await db.execute(select(AuthzRelation))).scalars().all() == []
        async with app_factory() as db:
            db.add(
                BuildWorkspace(
                    user_id=seed.u1.id,
                    tenant_id=seed.t1.id,
                    name="blocked",
                    path=f"/tmp/{uuid.uuid4()}",
                    root_path=f"/tmp/{uuid.uuid4()}",
                    slug="blocked",
                )
            )
            with pytest.raises(Exception):
                await db.commit()
            await db.rollback()

        # 租户上下文：当前事务生效，并跨 commit 后的新事务保持
        async with app_factory() as db:
            await activate_rls_tenant(db, seed.t1.id)
            rows = (await db.execute(select(BuildWorkspace))).scalars().all()
            assert [row.id for row in rows] == [seed.w1.id]
            rels = (await db.execute(select(AuthzRelation))).scalars().all()
            assert [row.id for row in rels] == [seed.r1.id]
            # 写入其它租户被 WITH CHECK 拒绝
            db.add(
                BuildWorkspace(
                    user_id=seed.u2.id,
                    tenant_id=seed.t2.id,
                    name="cross",
                    path=f"/tmp/{uuid.uuid4()}",
                    root_path=f"/tmp/{uuid.uuid4()}",
                    slug="cross",
                )
            )
            with pytest.raises(Exception):
                await db.commit()
            await db.rollback()
        reset_rls_context()

        # 新 session 从 ContextVar 继承（引擎 after_begin 注入）
        async with rls_scope(None, seed.t2.id):
            async with app_factory() as db2:
                rows = (await db2.execute(select(BuildWorkspace))).scalars().all()
                assert [row.id for row in rows] == [seed.w2.id]
                rels = (await db2.execute(select(AuthzRelation))).scalars().all()
                assert [row.id for row in rels] == [seed.r2.id]
            assert current_rls_context() == (seed.t2.id, False)
        assert current_rls_context() == (None, False)

        # rls_scope 对已存在事务立即 set_config
        async with app_factory() as db3:
            async with rls_scope(db3, seed.t1.id):
                rows = (await db3.execute(select(BuildWorkspace))).scalars().all()
                assert [row.id for row in rows] == [seed.w1.id]

        # 显式 bypass 才能跨租户（系统后台/运维）
        with rls_bypass():
            async with app_factory() as db4:
                rows = (await db4.execute(select(BuildWorkspace))).scalars().all()
                assert {row.id for row in rows} == {seed.w1.id, seed.w2.id}
            assert current_rls_context() == (None, True)
        assert current_rls_context() == (None, False)

        # 请求边界重置/恢复上下文
        tokens = set_rls_context(seed.t2.id, bypass=False)
        try:
            reset_tokens = reset_rls_context()
            assert current_rls_context() == (None, False)
            restore_rls_context(reset_tokens)
            assert current_rls_context() == (seed.t2.id, False)
        finally:
            restore_rls_context(tokens)

    _with_rls_env(run)


def test_rls_runtime_user_auth_request_and_background_scope(monkeypatch):
    async def run(env):
        seed = await _seed_rls(env)
        app_factory = env.app_factory

        async def override_db():
            async with app_factory() as db:
                yield db

        app.dependency_overrides[get_relation_db] = override_db
        transport = httpx.ASGITransport(app=app)
        try:
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                headers = {"Authorization": f"Bearer {_token(seed.u1.id, tid=seed.t1.id)}"}
                resp = await client.get("/api/build/workspaces", headers=headers)
                assert resp.status_code == 200
                data = resp.json()["data"]
                ids = {row["id"] for row in data}
                assert str(seed.w1.id) in ids
                assert str(seed.w2.id) not in ids

                # 另一租户只看到自己的
                h2 = {"Authorization": f"Bearer {_token(seed.u2.id, tid=seed.t2.id)}"}
                resp2 = await client.get("/api/build/workspaces", headers=h2)
                assert resp2.status_code == 200
                ids2 = {row["id"] for row in resp2.json()["data"]}
                assert str(seed.w2.id) in ids2
                assert str(seed.w1.id) not in ids2

                # 失败鉴权不会留下租户上下文
                bad = await client.get(
                    "/api/build/workspaces",
                    headers={"Authorization": "Bearer not-a-token"},
                )
                assert bad.status_code == 401
                assert current_rls_context() == (None, False)
        finally:
            app.dependency_overrides.pop(get_relation_db, None)

        # 后台任务必须显式 rls_scope 才能读对应租户；否则两表不可见
        async with app_factory() as db:
            assert (await db.execute(select(BuildWorkspace))).scalars().all() == []
            async with rls_scope(db, seed.u2.tenant_id):
                rows = (await db.execute(select(BuildWorkspace))).scalars().all()
                assert [row.id for row in rows] == [seed.w2.id]

    _with_rls_env(run)
