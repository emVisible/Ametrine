"""PAOS Wave 2C：个人实例包导出与空实例恢复测试。"""

from __future__ import annotations

import uuid

import httpx
import pytest
from jose import jwt
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from main import app
from src.client import get_relation_db
from src.config import algorithm, postgre_addr, secret_key
from src.models import Base, PersonalCompanion, Role, Tenant, TenantMember, User


def _token(user_id: int) -> str:
    return jwt.encode(
        {"sub": str(user_id), "tv": 0}, secret_key, algorithm=algorithm
    )


@pytest.fixture
async def bundle_api():
    schema = f"test_bundle_{uuid.uuid4().hex[:8]}"
    base = make_url(postgre_addr)
    admin_engine = create_async_engine(base, poolclass=None)
    engine = create_async_engine(
        base,
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
    )
    session = async_sessionmaker(engine, expire_on_commit=False)
    async with admin_engine.begin() as conn:
        await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        await conn.run_sync(
            lambda sync_conn: Base.metadata.create_all(sync_conn, checkfirst=False)
        )

    async def override_db():
        async with session() as db:
            yield db

    app.dependency_overrides[get_relation_db] = override_db
    try:
        async with session() as db:
            db.add(Role(id=1, name="user"))
            await db.flush()
            users, tenants = [], []
            for index in range(2):
                tenant = Tenant(
                    name=f"personal-bundle-{index}-{uuid.uuid4().hex[:6]}",
                    mode="personal",
                )
                db.add(tenant)
                await db.flush()
                user = User(
                    name=f"bundle-{index}-{uuid.uuid4().hex[:6]}",
                    password="x",
                    role_id=1,
                    is_active=True,
                    token_version=0,
                    preferences={
                        "response": {"language": "zh"},
                        "api_token": "should-not-export",
                    },
                    personal_tenant_id=tenant.id,
                )
                db.add(user)
                await db.flush()
                db.add(
                    TenantMember(
                        tenant_id=tenant.id,
                        user_id=user.id,
                        role="owner",
                        clearance="restricted",
                    )
                )
                users.append(user)
                tenants.append(tenant)
            # target already has default Amy only (allowed by empty-instance policy)
            db.add(
                PersonalCompanion(
                    tenant_id=tenants[1].id,
                    companion_id="amy",
                    name="TargetAmy",
                    tagline="",
                    color="sky",
                )
            )
            await db.commit()
            ids = {
                "source": users[0].id,
                "target": users[1].id,
                "source_tenant": tenants[0].id,
                "target_tenant": tenants[1].id,
            }
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            yield client, ids, session
    finally:
        app.dependency_overrides.pop(get_relation_db, None)
        await engine.dispose()
        async with admin_engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin_engine.dispose()


async def _seed_source(client, ids) -> dict:
    headers = {"Authorization": f"Bearer {_token(ids['source'])}"}
    calls = [
        (
            "PUT",
            "/api/personal/charter",
            {"content": "我的目标：做可携带的个人系统。", "note": "v1", "base_revision": 0},
        ),
        (
            "PATCH",
            "/api/personal/settings",
            {"actor": "泽航", "timezone": "Asia/Shanghai"},
        ),
        (
            "POST",
            "/api/personal/memory/items",
            {"text": "我喜欢喝乌龙茶", "memory_type": "preference"},
        ),
        ("POST", "/api/personal/ledger", {"text": "今天整理实例包"}),
        (
            "POST",
            "/api/personal/memory/companions",
            {"id": "lin", "name": "Lin", "tagline": "温柔", "color": "sky"},
        ),
    ]
    for method, path, body in calls:
        resp = await client.request(method, path, headers=headers, json=body)
        assert resp.status_code == 200, (path, resp.text)
    exported = await client.get("/api/personal/instance/bundle", headers=headers)
    assert exported.status_code == 200, exported.text
    return exported.json()["data"]


@pytest.mark.anyio
async def test_bundle_export_contents_and_preflight(bundle_api):
    client, ids, _session = bundle_api
    bundle = await _seed_source(client, ids)
    assert bundle["format"] == "ametrine.instance.bundle.v1"
    assert bundle["version"] == 1
    assert bundle["manifest"]["format"] == "ametrine.instance.v1"
    assert bundle["charter"]["versions"][0]["content"] == "我的目标：做可携带的个人系统。"
    assert bundle["settings"] == {"actor": "泽航", "timezone": "Asia/Shanghai"}
    assert bundle["preferences"]["response"] == {"language": "zh"}
    assert "api_token" not in bundle["preferences"]
    companion_ids = {item["id"] for item in bundle["companions"]}
    assert companion_ids == {"amy", "lin"}
    assert bundle["memory"]["format"] == "ametrine.memory.v1"
    memory_item = next(
        item for item in bundle["memory"]["items"] if item["text"] == "我喜欢喝乌龙茶"
    )
    assert memory_item["trust_level"] == "trusted" and memory_item["tainted"] is False
    assert len(bundle["ledger"]) >= 2
    assert "should-not-export" not in str(bundle)

    target_headers = {"Authorization": f"Bearer {_token(ids['target'])}"}
    preview = await client.post(
        "/api/personal/instance/import",
        headers=target_headers,
        json={"data": bundle, "dry_run": True},
    )
    assert preview.status_code == 200, preview.text
    data = preview.json()["data"]
    assert data["dry_run"] is True
    assert data["valid"] is True and data["applicable"] is True
    assert data["conflicts"] == [] and data["errors"] == []
    assert data["counts"] == {
        "ledger": len(bundle["ledger"]),
        "memory": 1,
        "charter_versions": 1,
        "companions": 2,
    }

    source_headers = {"Authorization": f"Bearer {_token(ids['source'])}"}
    occupied = await client.post(
        "/api/personal/instance/import",
        headers=source_headers,
        json={"data": bundle, "dry_run": True},
    )
    occupied_data = occupied.json()["data"]
    assert occupied_data["valid"] is True and occupied_data["applicable"] is False
    assert set(occupied_data["conflicts"]) >= {
        "ledger_not_empty",
        "memory_not_empty",
        "charter_not_empty",
        "custom_companions_present",
    }


@pytest.mark.anyio
async def test_bundle_apply_requires_confirm_empty_target_and_is_fail_closed(bundle_api):
    client, ids, _session = bundle_api
    bundle = await _seed_source(client, ids)
    target_headers = {"Authorization": f"Bearer {_token(ids['target'])}"}

    no_confirm = await client.post(
        "/api/personal/instance/import",
        headers=target_headers,
        json={"data": bundle, "dry_run": False, "confirm": False},
    )
    assert no_confirm.status_code == 422

    applied = await client.post(
        "/api/personal/instance/import",
        headers=target_headers,
        json={"data": bundle, "dry_run": False, "confirm": True},
    )
    assert applied.status_code == 200, applied.text
    result = applied.json()["data"]
    assert result["dry_run"] is False and result["applicable"] is True
    assert result["imported"]["ledger"] == len(bundle["ledger"])
    assert result["imported"]["memory"] == 1
    assert result["imported"]["charter_versions"] == 1
    assert result["imported"]["companions"] == 2

    verify = (
        await client.get("/api/personal/ledger/verify", headers=target_headers)
    ).json()["data"]
    assert verify["verdict"] == "ledger_ok"
    # source ledger rows + memory import trace
    assert verify["rows"] == len(bundle["ledger"]) + 1

    charter = (
        await client.get("/api/personal/charter", headers=target_headers)
    ).json()["data"]
    assert charter["charter"]["revision"] == 1
    assert "可携带的个人系统" in charter["charter"]["content"]

    settings = (
        await client.get("/api/personal/settings", headers=target_headers)
    ).json()["data"]
    assert settings == {"actor": "泽航", "timezone": "Asia/Shanghai"}

    companions = (
        await client.get("/api/personal/memory/companions", headers=target_headers)
    ).json()["data"]["items"]
    by_id = {item["id"]: item for item in companions}
    assert set(by_id) == {"amy", "lin"}
    assert by_id["amy"]["name"] == "Amy"
    assert by_id["lin"]["color"] == "sky"

    items = (
        await client.get("/api/personal/memory/items", headers=target_headers)
    ).json()["data"]["items"]
    assert len(items) == 1
    restored_memory = items[0]
    assert restored_memory["status"] == "candidate"
    assert restored_memory["origin"] == "imported"
    assert restored_memory["trust_level"] == "untrusted"
    assert restored_memory["tainted"] is True
    recall = (
        await client.get(
            "/api/personal/memory/recall?q=%E4%B9%8C%E9%BE%99%E8%8C%B6",
            headers=target_headers,
        )
    ).json()["data"]
    assert recall["items"] == []

    second = await client.post(
        "/api/personal/instance/import",
        headers=target_headers,
        json={"data": bundle, "dry_run": False, "confirm": True},
    )
    assert second.status_code == 409

    # Invalid bundle and tampered ledger fail preflight/application with explicit errors.
    bad = await client.post(
        "/api/personal/instance/import",
        headers=target_headers,
        json={"data": {"format": "nope", "version": 1}, "dry_run": True},
    )
    assert bad.json()["data"]["valid"] is False
    tampered = {**bundle, "ledger": [dict(bundle["ledger"][0], text="tampered")]}
    tampered_resp = await client.post(
        "/api/personal/instance/import",
        headers=target_headers,
        json={"data": tampered, "dry_run": False, "confirm": True},
    )
    assert tampered_resp.status_code == 422


@pytest.mark.anyio
async def test_bundle_apply_failure_cleans_partial_state(bundle_api, monkeypatch):
    client, ids, _session = bundle_api
    bundle = await _seed_source(client, ids)
    target_headers = {"Authorization": f"Bearer {_token(ids['target'])}"}

    import src.personal.instance_bundle as bundle_mod

    async def boom(*args, **kwargs):
        raise RuntimeError("injected companion failure")

    # Default amy is handled without create_companion; fail when creating custom companion.
    monkeypatch.setattr(bundle_mod, "create_companion", boom)

    failed = await client.post(
        "/api/personal/instance/import",
        headers=target_headers,
        json={"data": bundle, "dry_run": False, "confirm": True},
    )
    assert failed.status_code == 500

    verify = (
        await client.get("/api/personal/ledger/verify", headers=target_headers)
    ).json()["data"]
    assert verify["rows"] == 0 and verify["verdict"] == "ledger_ok"
    charter = (
        await client.get("/api/personal/charter", headers=target_headers)
    ).json()["data"]
    assert charter == {"charter": None, "versions": []}
    items = (
        await client.get("/api/personal/memory/items", headers=target_headers)
    ).json()["data"]
    assert items["total"] == 0
    companions = (
        await client.get("/api/personal/memory/companions", headers=target_headers)
    ).json()["data"]["items"]
    assert {item["id"] for item in companions} == {"amy"}
    assert companions[0]["name"] == "TargetAmy"
    # dry-run can now apply again after cleanup
    retry = await client.post(
        "/api/personal/instance/import",
        headers=target_headers,
        json={"data": bundle, "dry_run": True},
    )
    assert retry.json()["data"]["applicable"] is True
