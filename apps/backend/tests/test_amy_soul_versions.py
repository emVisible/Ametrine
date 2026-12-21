"""Amy SOUL 核心内容的版本化更新：service + HTTP 边界测试。"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import HTTPException
from jose import jwt
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from main import app
from src.amy.soul import load_seed_soul
from src.amy.soul_service import AmySoulService
from src.client import get_relation_db
from src.config import algorithm, postgre_addr, secret_key
from src.models import AmySoulVersion, Base, Message, PluginAudit, Role, User
from src.utils.security import hash


def _with_db(callback):
    schema = f"test_amy_soul_{uuid.uuid4().hex[:8]}"
    base = make_url(postgre_addr)
    admin = create_async_engine(base, poolclass=None)
    engine = create_async_engine(
        base, connect_args={"server_settings": {"search_path": f"{schema},public"}}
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


async def _seed_users(db):
    db.add_all([Role(id=1, name="user"), Role(id=3, name="admin")])
    await db.flush()
    admin = User(
        name=f"admin-{uuid.uuid4().hex[:6]}",
        password="x",
        role_id=3,
        is_active=True,
        token_version=0,
    )
    user = User(
        name=f"user-{uuid.uuid4().hex[:6]}",
        password="x",
        role_id=1,
        is_active=True,
        token_version=0,
    )
    db.add_all([admin, user])
    await db.commit()
    return admin, user


def test_soul_service_seed_version_preview_rollback_and_audit():
    async def run(factory):
        async with factory() as db:
            admin, _ = await _seed_users(db)
            svc = AmySoulService(db)
            seed = load_seed_soul()
            first = await svc.ensure_seed()
            second = await svc.ensure_seed()
            assert first.id == second.id
            assert first.version == seed.version == "1.0.0"
            assert first.revision == 1 and first.is_active
            assert first.content == seed.content and first.sha256 == seed.sha256

            preview = await svc.preview("新的原则\n- 先核实")
            assert preview["base_version"] == "1.0.0"
            assert preview["changed"] is True
            assert "+新的原则" in preview["diff"]

            created = await svc.create_version(
                admin,
                content="新的原则\n- 先核实",
                note="第一次更新",
                base_version="1.0.0",
            )
            assert created["version"] == "1.0.1"
            assert created["revision"] == 2 and created["is_active"]
            snapshot = await svc.current_snapshot()
            assert snapshot.version == "1.0.1"
            assert snapshot.content == "新的原则\n- 先核实"

            with pytest.raises(HTTPException) as conflict:
                await svc.create_version(
                    admin, content="另一版", note="", base_version="1.0.0"
                )
            assert conflict.value.status_code == 409

            with pytest.raises(HTTPException) as duplicate:
                await svc.create_version(
                    admin, content="新的原则\n- 先核实", note="", base_version="1.0.1"
                )
            assert duplicate.value.status_code == 409

            rolled = await svc.rollback(
                admin, target_version="1.0.0", base_version="1.0.1", note="恢复初版"
            )
            assert rolled["version"] == "1.0.2"
            assert rolled["revision"] == 3
            snapshot = await svc.current_snapshot()
            assert snapshot.content == seed.content
            assert snapshot.version == "1.0.2"

            view = await svc.view()
            assert view["version"] == "1.0.2"
            assert [item["version"] for item in view["versions"]] == [
                "1.0.2",
                "1.0.1",
                "1.0.0",
            ]
            assert view["versions"][0]["is_active"] is True
            assert all("content" not in item for item in view["versions"])

            rows = (
                await db.execute(select(AmySoulVersion).order_by(AmySoulVersion.revision))
            ).scalars().all()
            assert [(row.version, row.is_active) for row in rows] == [
                ("1.0.0", False),
                ("1.0.1", False),
                ("1.0.2", True),
            ]
            audits = (
                await db.execute(
                    select(PluginAudit)
                    .where(PluginAudit.profile == "amy-soul")
                    .order_by(PluginAudit.id)
                )
            ).scalars().all()
            assert [item.action for item in audits] == ["soul_version", "soul_rollback"]
            assert all(item.user_id == admin.id for item in audits)
            assert audits[1].detail["rolled_back_to"] == "1.0.0"

    return _with_db(run)


def test_soul_service_validates_content_and_fails_without_active_version():
    async def run(factory):
        async with factory() as db:
            admin, _ = await _seed_users(db)
            svc = AmySoulService(db)
            await svc.ensure_seed()
            with pytest.raises(HTTPException) as blank:
                await svc.create_version(admin, content="  ", note="", base_version="1.0.0")
            assert blank.value.status_code == 422
            with pytest.raises(HTTPException) as too_long:
                await svc.create_version(
                    admin, content="x" * 12001, note="", base_version="1.0.0"
                )
            assert too_long.value.status_code == 422

            rows = (await db.execute(select(AmySoulVersion))).scalars().all()
            for row in rows:
                row.is_active = False
            await db.commit()
            with pytest.raises(HTTPException) as missing:
                await svc.current_snapshot()
            assert missing.value.status_code == 503
            with pytest.raises(HTTPException) as missing_view:
                await svc.view()
            assert missing_view.value.status_code == 503

    return _with_db(run)


def test_prepared_turn_uses_active_snapshot_and_blocks_without_active():
    from src.amy.service import _build_messages, prepare_amy_turn
    from src.chat.dto import AmyScopeIn, ChatRequest
    from src.chat.history import ChatHistoryService

    class _Personal:
        async def context_for(self, user):
            return {"prompt": "", "references": [], "event_ids": []}

    async def run(factory):
        async with factory() as db:
            admin, user = await _seed_users(db)
            svc = AmySoulService(db)
            await svc.ensure_seed()
            history = ChatHistoryService(db)
            personal = _Personal()

            async def prepare(conversation_id=None):
                return await prepare_amy_turn(
                    user=user,
                    dto=ChatRequest(
                        conversation_id=conversation_id,
                        message="你好",
                        surface="amy",
                        intent="answer",
                        scope=AmyScopeIn(mode="off"),
                    ),
                    history_service=history,
                    perm_service=None,
                    personal_service=personal,
                )

            first = await prepare()
            first_messages, first_meta = _build_messages(first, [], [], "none", None)
            assert first.soul.version == "1.0.0"
            assert load_seed_soul().content in first_messages[0]["content"]
            assert first_meta["soul_version"] == "1.0.0"

            created = await svc.create_version(
                admin,
                content="第二版：先核实，再回答。",
                note="更新",
                base_version="1.0.0",
            )
            assert created["version"] == "1.0.1"

            second = await prepare(str(first.conversation.id))
            assert second.conversation.id == first.conversation.id
            assert second.history == [{"role": "user", "content": "你好"}]
            messages, meta = _build_messages(second, [], [], "none", None)
            assert "第二版：先核实，再回答。" in messages[0]["content"]
            assert load_seed_soul().content not in messages[0]["content"]
            assert meta["soul_version"] == "1.0.1"
            assert meta["soul_hash"] == created["sha256"]

            for row in (await db.execute(select(AmySoulVersion))).scalars().all():
                row.is_active = False
            await db.commit()
            before = (
                await db.execute(select(func.count()).select_from(Message))
            ).scalar_one()
            with pytest.raises(HTTPException) as missing:
                await prepare(str(first.conversation.id))
            assert missing.value.status_code == 503
            after = (
                await db.execute(select(func.count()).select_from(Message))
            ).scalar_one()
            assert after == before

    return _with_db(run)


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _token(user_id: int) -> str:
    return jwt.encode({"sub": str(user_id), "tv": 0}, secret_key, algorithm=algorithm)


@pytest.fixture
async def api(anyio_backend):
    schema = f"test_amy_soul_api_{uuid.uuid4().hex[:8]}"
    base = make_url(postgre_addr)
    admin_engine = create_async_engine(base, poolclass=None)
    engine = create_async_engine(
        base, connect_args={"server_settings": {"search_path": f"{schema},public"}}
    )
    session = async_sessionmaker(engine, expire_on_commit=False)
    async with admin_engine.begin() as conn:
        await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    async with engine.begin() as conn:
        await conn.run_sync(
            lambda sync_conn: Base.metadata.create_all(sync_conn, checkfirst=False)
        )

    async def override_db():
        async with session() as db:
            yield db

    app.dependency_overrides[get_relation_db] = override_db
    try:
        async with session() as db:
            admin, user = await _seed_users(db)
            await AmySoulService(db).ensure_seed()
            ids = {"admin": admin.id, "user": user.id}
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            yield client, ids
    finally:
        app.dependency_overrides.pop(get_relation_db, None)
        await engine.dispose()
        async with admin_engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin_engine.dispose()


@pytest.mark.anyio
async def test_soul_api_read_create_preview_rollback_and_permissions(api):
    client, ids = api
    user_headers = {"Authorization": f"Bearer {_token(ids['user'])}"}
    admin_headers = {"Authorization": f"Bearer {_token(ids['admin'])}"}

    current = await client.get("/api/chat/amy/soul", headers=user_headers)
    assert current.status_code == 200
    body = current.json()["data"]
    assert body["version"] == "1.0.0"
    assert body["revision"] == 1
    assert body["versions"][0]["version"] == "1.0.0"

    denied_preview = await client.post(
        "/api/chat/amy/soul/preview", headers=user_headers, json={"content": "新内容"}
    )
    assert denied_preview.status_code == 403
    denied_create = await client.post(
        "/api/chat/amy/soul",
        headers=user_headers,
        json={"content": "新内容", "note": "", "base_version": "1.0.0"},
    )
    assert denied_create.status_code == 403
    denied_rollback = await client.post(
        "/api/chat/amy/soul/rollback",
        headers=user_headers,
        json={"version": "1.0.0", "base_version": "1.0.0", "note": ""},
    )
    assert denied_rollback.status_code == 403

    preview = await client.post(
        "/api/chat/amy/soul/preview",
        headers=admin_headers,
        json={"content": "第二版：先核实，再回答"},
    )
    assert preview.status_code == 200
    assert "+第二版：先核实，再回答" in preview.json()["data"]["diff"]

    created = await client.post(
        "/api/chat/amy/soul",
        headers=admin_headers,
        json={"content": "第二版：先核实，再回答", "note": "收紧判断准则", "base_version": "1.0.0"},
    )
    assert created.status_code == 200
    assert created.json()["data"]["version"] == "1.0.1"

    stale = await client.post(
        "/api/chat/amy/soul",
        headers=admin_headers,
        json={"content": "第三版", "note": "", "base_version": "1.0.0"},
    )
    assert stale.status_code == 409

    blank = await client.post(
        "/api/chat/amy/soul",
        headers=admin_headers,
        json={"content": "   ", "note": "", "base_version": "1.0.1"},
    )
    assert blank.status_code == 422

    rolled = await client.post(
        "/api/chat/amy/soul/rollback",
        headers=admin_headers,
        json={"version": "1.0.0", "base_version": "1.0.1", "note": "恢复初版"},
    )
    assert rolled.status_code == 200
    assert rolled.json()["data"]["version"] == "1.0.2"

    after = await client.get("/api/chat/amy/soul", headers=user_headers)
    assert after.json()["data"]["version"] == "1.0.2"
    assert after.json()["data"]["content"] == load_seed_soul().content
