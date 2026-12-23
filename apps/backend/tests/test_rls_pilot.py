"""RLS 试点：非 superuser 角色下 build_workspace 必须按 app.tenant_id 隔离。"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from src.config import postgre_addr
from src.models import Base, BuildWorkspace, Role, Tenant, User


def _policy_sql(table: str) -> list[str]:
    # 与迁移 t6c7d8e9f0a1 保持同一条策略语义（测试在独立 schema 上重放）。
    return [
        f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY",
        f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY",
        f"CREATE POLICY tenant_isolation ON {table} FOR ALL "
        "USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::int "
        "OR current_setting('app.bypass_tenant_rls', true) = 'on') "
        "WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::int "
        "OR current_setting('app.bypass_tenant_rls', true) = 'on')",
    ]


def test_rls_pilot_blocks_cross_tenant_rows_without_bypass():
    schema = f"test_rls_{uuid.uuid4().hex[:8]}"
    role = f"rls_role_{uuid.uuid4().hex[:8]}"
    base = make_url(postgre_addr)
    admin_engine = create_async_engine(base, poolclass=NullPool)
    engine = create_async_engine(
        base,
        poolclass=NullPool,
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def run():
        async with admin_engine.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            await conn.execute(text(f'CREATE ROLE "{role}" NOSUPERUSER NOBYPASSRLS'))
        try:
            async with engine.begin() as conn:
                await conn.run_sync(
                    lambda sync_conn: Base.metadata.create_all(
                        sync_conn, checkfirst=False
                    )
                )
                for stmt in _policy_sql("build_workspace"):
                    await conn.execute(text(stmt))
            async with factory() as db:
                db.add_all([Role(id=1, name="user"), Role(id=3, name="admin")])
                await db.flush()
                t1 = Tenant(name=f"t1-{uuid.uuid4().hex[:6]}", mode="knowledge")
                t2 = Tenant(name=f"t2-{uuid.uuid4().hex[:6]}", mode="knowledge")
                db.add_all([t1, t2])
                await db.flush()
                u1 = User(
                    name=f"u1-{uuid.uuid4().hex[:6]}", password="x", role_id=1,
                    is_active=True, token_version=0, tenant_id=t1.id,
                )
                u2 = User(
                    name=f"u2-{uuid.uuid4().hex[:6]}", password="x", role_id=1,
                    is_active=True, token_version=0, tenant_id=t2.id,
                )
                db.add_all([u1, u2])
                await db.flush()
                w1 = BuildWorkspace(
                    user_id=u1.id, tenant_id=t1.id, name="w1", path=f"/tmp/{uuid.uuid4()}",
                    root_path=f"/tmp/{uuid.uuid4()}", slug="w1",
                )
                w2 = BuildWorkspace(
                    user_id=u2.id, tenant_id=t2.id, name="w2", path=f"/tmp/{uuid.uuid4()}",
                    root_path=f"/tmp/{uuid.uuid4()}", slug="w2",
                )
                db.add_all([w1, w2])
                await db.commit()
                ids = (w1.id, w2.id, t1.id, t2.id, u1.id)

            async with admin_engine.begin() as conn:
                await conn.execute(
                    text(f'GRANT USAGE ON SCHEMA "{schema}" TO "{role}"')
                )
                await conn.execute(
                    text(
                        f'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE "{schema}".build_workspace TO "{role}"'
                    )
                )

            async def query_visible(settings: dict[str, str]) -> list[str]:
                async with engine.connect() as conn:
                    await conn.execute(text(f'SET ROLE "{role}"'))
                    for key, value in settings.items():
                        await conn.execute(
                            text("SELECT set_config(:k, :v, false)"),
                            {"k": key, "v": value},
                        )
                    rows = (await conn.execute(text("SELECT id FROM build_workspace"))).scalars().all()
                    return [str(r) for r in rows]

            # 绑定租户 1 只能看到 w1；绑定租户 2 只能看到 w2；未绑定看不到任何行。
            assert await query_visible({"app.tenant_id": str(ids[2])}) == [str(ids[0])]
            assert await query_visible({"app.tenant_id": str(ids[3])}) == [str(ids[1])]
            assert await query_visible({}) == []
            # 显式 bypass（运维/迁移窗口）才允许看全量。
            assert sorted(await query_visible({"app.bypass_tenant_rls": "on"})) == sorted(
                [str(ids[0]), str(ids[1])]
            )

            # WITH CHECK：绑定租户 1 时写入 tenant2 的行被 DB 拒绝；写 tenant1 成功。
            async with engine.connect() as conn:
                await conn.execute(text(f'SET ROLE "{role}"'))
                await conn.execute(
                    text("SELECT set_config('app.tenant_id', :v, false)"),
                    {"v": str(ids[2])},
                )
                with pytest.raises(Exception):
                    await conn.execute(
                        text(
                            "INSERT INTO build_workspace "
                            "(id, user_id, tenant_id, name, path, root_path, slug, capabilities, status, kind, meta) "
                            "VALUES (:id, :uid, :tid, 'bad', '/tmp/bad', '/tmp/bad', 'bad', '{}'::jsonb, 'active', 'project', '{}'::jsonb)"
                        ),
                        {"id": uuid.uuid4(), "uid": ids[4], "tid": ids[3]},
                    )
                await conn.rollback()
            async with engine.connect() as conn:
                await conn.execute(text(f'SET ROLE "{role}"'))
                await conn.execute(
                    text("SELECT set_config('app.tenant_id', :v, false)"),
                    {"v": str(ids[2])},
                )
                await conn.execute(
                    text(
                        "INSERT INTO build_workspace "
                        "(id, user_id, tenant_id, name, path, root_path, slug, capabilities, status, kind, meta) "
                        "VALUES (:id, :uid, :tid, 'ok', '/tmp/ok', '/tmp/ok', 'ok', '{}'::jsonb, 'active', 'project', '{}'::jsonb)"
                    ),
                    {"id": uuid.uuid4(), "uid": ids[4], "tid": ids[2]},
                )
                await conn.commit()
        finally:
            await engine.dispose()
            async with admin_engine.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
                await conn.execute(text(f'DROP ROLE IF EXISTS "{role}"'))
            await admin_engine.dispose()

    asyncio.run(run())
