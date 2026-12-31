"""个人记忆增量同步（游标/变更/删除/resync/分页/租户隔离）测试。"""

from __future__ import annotations

import asyncio
import uuid
import httpx
from jose import jwt
from sqlalchemy import text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from main import app
from src.client import get_relation_db
from src.config import algorithm, postgre_addr, secret_key
from src.models import (
    Base,
    PersonalLedger,
    PersonalMemoryItem,
    Role,
    Tenant,
    TenantMember,
    User,
)
from src.personal.projection import MemoryProjection
from src.personal.service import PersonalService
from src.personal.sync import MemorySyncService, encode_cursor, parse_cursor


def _with_db(callback):
    schema = f"test_memory_sync_{uuid.uuid4().hex[:8]}"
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
        db.add(Role(id=1, name="user"))
        await db.flush()
        tenants = []
        for tag in ("a", "b"):
            t = Tenant(name=f"sync-{tag}-{uuid.uuid4().hex[:6]}", mode="personal")
            db.add(t)
            await db.flush()
            u = User(
                name=f"sync-{tag}-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=1,
                is_active=True,
                token_version=0,
                personal_tenant_id=t.id,
                tenant_id=t.id,
            )
            db.add(u)
            await db.flush()
            db.add(TenantMember(tenant_id=t.id, user_id=u.id, role="owner"))
            tenants.append((u, t))
        await db.commit()
        return (
            tenants[0][0].id,
            tenants[0][1].id,
            tenants[1][0].id,
            tenants[1][1].id,
        )


def test_memory_sync_cursor_changes_deletes_resync_and_isolation():
    async def run(factory):
        _uid, tid, _other_uid, other_tid = await _seed(factory)
        async with factory() as db:
            service = MemorySyncService(db)
            projection = MemoryProjection(db)
            first = await service.sync(tid)
            assert first["full"] is True and first["resync_required"] is False
            assert first["items"] == [] and first["deleted"] == []
            c0 = first["cursor"]

            m1 = await projection.remember(
                tid,
                actor="owner",
                memory_type="preference",
                text="我喜欢乌龙茶",
                evidence=[
                    {
                        "source_kind": "message",
                        "source_id": "msg:1",
                        "quote": "我喜欢乌龙茶",
                    }
                ],
            )
            changed = await service.sync(tid, cursor=c0)
            assert changed["full"] is False
            assert [item["id"] for item in changed["items"]] == [m1.id]
            assert changed["items"][0]["text"] == "我喜欢乌龙茶"
            assert changed["items"][0]["evidence"]
            assert [ev["op"] for ev in changed["events"]] == ["remember"]
            assert changed["cursor"] != c0
            c1 = changed["cursor"]

            # no changes -> no-op, same cursor
            noop = await service.sync(tid, cursor=c1)
            assert noop["items"] == [] and noop["deleted"] == [] and noop["events"] == []
            assert noop["cursor"] == c1

            await projection.update_item(
                tid, m1.id, actor="owner", text="我喜欢乌龙茶和绿茶"
            )
            updated = await service.sync(tid, cursor=c1)
            assert len(updated["items"]) == 1
            assert updated["items"][0]["text"] == "我喜欢乌龙茶和绿茶"
            c2 = updated["cursor"]

            await projection.forget(tid, m1.id, actor="owner", reason="test")
            forgot = await service.sync(tid, cursor=c2)
            assert forgot["items"][0]["status"] == "retracted"
            assert forgot["items"][0]["text"] == "[已忘记]"
            c3 = forgot["cursor"]

            # Simulate an erase marker + removed projection row (deleted tombstone sync)
            await PersonalService(db)._append(  # noqa: SLF001
                tid,
                text=f"[memory:erase] {m1.id}",
                actor="owner",
                kind="memory",
                source="memory_core",
                provenance={"memory_op": "erase", "memory_id": m1.id},
            )
            await db.execute(
                PersonalMemoryItem.__table__.delete().where(
                    PersonalMemoryItem.id == m1.id
                )
            )
            await db.commit()
            deleted = await service.sync(tid, cursor=c3)
            assert deleted["deleted"] == [m1.id]
            assert deleted["items"] == []
            c4 = deleted["cursor"]

            # Invalid cursor / rewritten chain -> full resync with current snapshot
            bad = await service.sync(tid, cursor="v1:not-a-cursor")
            assert bad["full"] is True and bad["resync_required"] is True
            assert bad["items"] == [] and bad["deleted"] == []

            m2 = await projection.remember(
                tid,
                actor="owner",
                memory_type="preference",
                text="我常用的语言是中文",
                evidence=[
                    {
                        "source_kind": "message",
                        "source_id": "msg:2",
                        "quote": "使用中文",
                    }
                ],
            )
            m3 = await projection.remember(
                tid,
                actor="owner",
                memory_type="preference",
                text="我的工作时区是 UTC+8",
                evidence=[
                    {
                        "source_kind": "message",
                        "source_id": "msg:3",
                        "quote": "UTC+8",
                    }
                ],
            )
            # Rewritten cursor row hash (as physical erase re-chains) forces resync.
            c4_seq = int(parse_cursor(c4)[1])
            await db.execute(
                update(PersonalLedger)
                .where(PersonalLedger.tenant_id == tid, PersonalLedger.seq == c4_seq)
                .values(hash="f" * 64)
            )
            await db.commit()
            resync = await service.sync(tid, cursor=c4)
            assert resync["full"] is True and resync["resync_required"] is True
            assert {i["id"] for i in resync["items"]} == {m2.id, m3.id}

            # paginated change feed
            current = await service.sync(tid)  # fresh full cursor
            c5 = current["cursor"]
            m4 = await projection.remember(
                tid,
                actor="owner",
                memory_type="preference",
                text="我喜欢吃苹果",
                evidence=[
                    {
                        "source_kind": "message",
                        "source_id": "msg:4",
                        "quote": "喜欢吃苹果",
                    }
                ],
            )
            m5 = await projection.remember(
                tid,
                actor="owner",
                memory_type="preference",
                text="我喜欢喝咖啡",
                evidence=[
                    {
                        "source_kind": "message",
                        "source_id": "msg:5",
                        "quote": "喜欢喝咖啡",
                    }
                ],
            )
            page1 = await service.sync(tid, cursor=c5, limit=1)
            assert page1["has_more"] is True
            assert [i["id"] for i in page1["items"]] == [m4.id]
            page2 = await service.sync(tid, cursor=page1["cursor"], limit=1)
            assert page2["has_more"] is False
            assert [i["id"] for i in page2["items"]] == [m5.id]

            other = await service.sync(other_tid)
            assert other["items"] == []
            assert other["full"] is True

            # helper sanity
            assert parse_cursor(encode_cursor(0, None)) == ("valid", 0, "")
            assert parse_cursor("v1:0:bogus")[0] == "invalid"
            assert parse_cursor("")[0] == "empty"

    _with_db(run)


def _token(user_id: int) -> str:
    return jwt.encode(
        {"sub": str(user_id), "tv": 0}, secret_key, algorithm=algorithm
    )


def test_memory_sync_http_endpoint_requires_auth_and_returns_cursor():
    async def run(factory):
        uid, tid, _other_uid, _other_tid = await _seed(factory)
        async with factory() as db:
            row = await MemoryProjection(db).remember(
                tid,
                actor="owner",
                memory_type="preference",
                text="我喜欢同步笔记",
                evidence=[
                    {
                        "source_kind": "message",
                        "source_id": "msg:http",
                        "quote": "同步笔记",
                    }
                ],
            )
            item_id = row.id

        async def override_db():
            async with factory() as db:
                yield db

        app.dependency_overrides[get_relation_db] = override_db
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                headers = {"Authorization": f"Bearer {_token(uid)}"}
                assert (await client.get("/api/personal/memory/sync")).status_code == 401
                first = await client.get("/api/personal/memory/sync", headers=headers)
                assert first.status_code == 200, first.text
                data = first.json()["data"]
                assert data["full"] is True
                assert [i["id"] for i in data["items"]] == [item_id]
                assert data["cursor"].startswith("v1:")
                bad = await client.get(
                    "/api/personal/memory/sync?cursor=v1:bogus:0000000000000000",
                    headers=headers,
                )
                assert bad.status_code == 200
                assert bad.json()["data"]["resync_required"] is True
        finally:
            app.dependency_overrides.pop(get_relation_db, None)

    _with_db(run)
