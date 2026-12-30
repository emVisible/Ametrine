"""PAOS Wave 4：非空个人实例合并（bundle merge）测试。"""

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
from src.models import (
    Base,
    PersonalCompanion,
    PluginAudit,
    Role,
    Tenant,
    TenantMember,
    User,
)


def _token(user_id: int) -> str:
    return jwt.encode(
        {"sub": str(user_id), "tv": 0}, secret_key, algorithm=algorithm
    )


@pytest.fixture
async def merge_api():
    schema = f"test_merge_{uuid.uuid4().hex[:8]}"
    base = make_url(postgre_addr)
    admin_engine = create_async_engine(base)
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
                    name=f"personal-merge-{index}-{uuid.uuid4().hex[:6]}",
                    mode="personal",
                )
                db.add(tenant)
                await db.flush()
                user = User(
                    name=f"merge-{index}-{uuid.uuid4().hex[:6]}",
                    password="x",
                    role_id=1,
                    is_active=True,
                    token_version=0,
                    preferences={"response": {"language": "zh"}},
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
            {"content": "来源宪章：可携带的个人系统。", "note": "v1", "base_revision": 0},
        ),
        (
            "PATCH",
            "/api/personal/settings",
            {"actor": "泽航", "timezone": "Asia/Shanghai"},
        ),
        (
            "POST",
            "/api/personal/memory/items",
            {"text": "重复记忆", "memory_type": "fact"},
        ),
        (
            "POST",
            "/api/personal/memory/items",
            {"text": "新增记忆", "memory_type": "fact"},
        ),
        ("POST", "/api/personal/ledger", {"text": "来源账本事件"}),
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


async def _seed_target(client, ids, session) -> None:
    headers = {"Authorization": f"Bearer {_token(ids['target'])}"}
    calls = [
        (
            "PUT",
            "/api/personal/charter",
            {"content": "本地宪章：保留我自己的方向。", "note": "local", "base_revision": 0},
        ),
        (
            "PATCH",
            "/api/personal/settings",
            {"actor": "本地用户", "timezone": "Asia/Shanghai"},
        ),
        (
            "POST",
            "/api/personal/memory/items",
            {"text": "重复记忆", "memory_type": "fact"},
        ),
        (
            "POST",
            "/api/personal/memory/items",
            {"text": "本地记忆", "memory_type": "fact"},
        ),
        ("POST", "/api/personal/ledger", {"text": "本地账本事件"}),
        (
            "POST",
            "/api/personal/memory/companions",
            {"id": "kai", "name": "Kai", "tagline": "可靠", "color": "rose"},
        ),
    ]
    for method, path, body in calls:
        resp = await client.request(method, path, headers=headers, json=body)
        assert resp.status_code == 200, (path, resp.text)
    async with session() as db:
        target = await db.get(User, ids["target"])
        target.preferences = {
            "personal": dict(target.preferences or {}).get("personal"),
            "theme": "dark",
            "api_token": "local-secret",
        }
        await db.commit()


def _target_headers(ids) -> dict:
    return {"Authorization": f"Bearer {_token(ids['target'])}"}


@pytest.mark.anyio
async def test_bundle_merge_plan_apply_idempotent_and_empty_ledger(merge_api):
    client, ids, session = merge_api
    bundle = await _seed_source(client, ids)
    await _seed_target(client, ids, session)
    target_headers = _target_headers(ids)

    baseline_verify = (
        await client.get("/api/personal/ledger/verify", headers=target_headers)
    ).json()["data"]
    baseline_memory = (
        await client.get("/api/personal/memory/items", headers=target_headers)
    ).json()["data"]
    baseline_charter = (
        await client.get("/api/personal/charter", headers=target_headers)
    ).json()["data"]

    # default restore still refuses non-empty target
    restore = await client.post(
        "/api/personal/instance/import",
        headers=target_headers,
        json={"data": bundle, "dry_run": False, "confirm": True},
    )
    assert restore.status_code == 409

    bad_mode = await client.post(
        "/api/personal/instance/import",
        headers=target_headers,
        json={"data": bundle, "dry_run": True, "mode": "bogus"},
    )
    assert bad_mode.status_code == 422

    preview = await client.post(
        "/api/personal/instance/import",
        headers=target_headers,
        json={"data": bundle, "dry_run": True, "mode": "merge"},
    )
    assert preview.status_code == 200, preview.text
    plan_data = preview.json()["data"]
    assert plan_data["mode"] == "merge"
    assert plan_data["valid"] is True and plan_data["applicable"] is True
    assert set(plan_data["conflicts"]) >= {
        "ledger_not_empty",
        "memory_not_empty",
        "charter_not_empty",
        "custom_companions_present",
    }
    plan = plan_data["merge_plan"]
    assert plan["ledger"]["action"] == "skip"
    assert plan["ledger"]["reason"] == "non_empty_ledger"
    assert plan["ledger"]["rows"] == len(bundle["ledger"])
    assert plan["memory"]["candidates"] == 1
    assert plan["memory"]["duplicates"] == 1
    assert plan["charter"] == {
        "action": "skip",
        "versions": 1,
        "reason": "charter_exists",
    }
    assert plan["companions"]["add"] == ["lin"]
    assert plan["companions"]["skip"] == ["amy"]
    assert plan["preferences"]["fill"] == ["response"]
    assert plan["settings"]["action"] == "skip"

    # dry-run writes nothing
    after_preview_verify = (
        await client.get("/api/personal/ledger/verify", headers=target_headers)
    ).json()["data"]
    assert after_preview_verify == baseline_verify
    after_preview_items = (
        await client.get("/api/personal/memory/items", headers=target_headers)
    ).json()["data"]
    assert after_preview_items["total"] == baseline_memory["total"] == 2

    applied = await client.post(
        "/api/personal/instance/import",
        headers=target_headers,
        json={"data": bundle, "dry_run": False, "confirm": True, "mode": "merge"},
    )
    assert applied.status_code == 200, applied.text
    result = applied.json()["data"]
    assert result["mode"] == "merge"
    assert result["imported"] == {
        "ledger": 0,
        "memory": 1,
        "charter_versions": 0,
        "companions": 1,
        "preferences": 1,
    }

    verify = (
        await client.get("/api/personal/ledger/verify", headers=target_headers)
    ).json()["data"]
    assert verify["verdict"] == "ledger_ok"
    # memory import appends one local trace row; incoming ledger is not merged
    assert verify["rows"] == baseline_verify["rows"] + 1

    items_data = (
        await client.get("/api/personal/memory/items", headers=target_headers)
    ).json()["data"]
    assert items_data["total"] == 3
    by_text = {item["text"]: item for item in items_data["items"]}
    assert "本地记忆" in by_text
    assert "重复记忆" in by_text
    imported_item = by_text["新增记忆"]
    assert imported_item["status"] == "candidate"
    assert imported_item["origin"] == "imported"
    assert imported_item["trust_level"] == "untrusted"
    assert imported_item["tainted"] is True
    assert sum(1 for item in items_data["items"] if item["text"] == "重复记忆") == 1

    charter = (
        await client.get("/api/personal/charter", headers=target_headers)
    ).json()["data"]
    assert charter["charter"]["revision"] == baseline_charter["charter"]["revision"]
    assert "本地宪章" in charter["charter"]["content"]
    assert "来源宪章" not in charter["charter"]["content"]

    settings = (
        await client.get("/api/personal/settings", headers=target_headers)
    ).json()["data"]
    assert settings == {"actor": "本地用户", "timezone": "Asia/Shanghai"}

    companions = (
        await client.get("/api/personal/memory/companions", headers=target_headers)
    ).json()["data"]["items"]
    by_id = {item["id"]: item for item in companions}
    assert set(by_id) == {"amy", "kai", "lin"}
    assert by_id["amy"]["name"] == "TargetAmy"
    assert by_id["kai"]["name"] == "Kai"
    assert by_id["lin"]["color"] == "sky"

    manifest = (
        await client.get("/api/personal/instance/manifest", headers=target_headers)
    ).json()["data"]
    assert manifest["preferences"]["theme"] == "dark"
    assert manifest["preferences"]["response"] == {"language": "zh"}
    assert "api_token" not in manifest["preferences"]

    async with session() as db:
        audits = (
            await db.execute(
                select(PluginAudit).where(
                    PluginAudit.tenant_id == ids["target_tenant"],
                    PluginAudit.action == "instance_merge",
                )
            )
        ).scalars().all()
        assert len(audits) == 1
        target = await db.get(User, ids["target"])
        assert target.preferences.get("api_token") == "local-secret"
        assert target.preferences.get("personal", {}).get("actor") == "本地用户"

    # second merge is idempotent: everything skipped/duplicate
    second_preview = await client.post(
        "/api/personal/instance/import",
        headers=target_headers,
        json={"data": bundle, "dry_run": True, "mode": "merge"},
    )
    second_plan = second_preview.json()["data"]["merge_plan"]
    assert second_plan["memory"]["candidates"] == 0
    assert second_plan["memory"]["duplicates"] == 2
    assert second_plan["companions"]["add"] == []
    assert second_plan["preferences"]["fill"] == []
    assert second_plan["ledger"]["action"] == "skip"
    second_apply = await client.post(
        "/api/personal/instance/import",
        headers=target_headers,
        json={"data": bundle, "dry_run": False, "confirm": True, "mode": "merge"},
    )
    assert second_apply.status_code == 200
    assert second_apply.json()["data"]["imported"] == {
        "ledger": 0,
        "memory": 0,
        "charter_versions": 0,
        "companions": 0,
        "preferences": 0,
    }
    third_items = (
        await client.get("/api/personal/memory/items", headers=target_headers)
    ).json()["data"]
    assert third_items["total"] == 3

    # fresh empty instance with merge mode can import the ledger chain as-is
    async with session() as db:
        tenant = Tenant(name=f"merge-fresh-{uuid.uuid4().hex[:6]}", mode="personal")
        db.add(tenant)
        await db.flush()
        user = User(
            name=f"merge-fresh-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            preferences={},
            personal_tenant_id=tenant.id,
        )
        db.add(user)
        await db.flush()
        db.add(
            TenantMember(
                tenant_id=tenant.id, user_id=user.id, role="owner", clearance="restricted"
            )
        )
        await db.commit()
        fresh_id = user.id
    fresh_headers = {"Authorization": f"Bearer {_token(fresh_id)}"}
    fresh_preview = await client.post(
        "/api/personal/instance/import",
        headers=fresh_headers,
        json={"data": bundle, "dry_run": True, "mode": "merge"},
    )
    fresh_plan = fresh_preview.json()["data"]["merge_plan"]
    assert fresh_plan["ledger"]["action"] == "import"
    assert fresh_plan["charter"]["action"] == "import"
    assert fresh_plan["memory"]["candidates"] == 2
    fresh_apply = await client.post(
        "/api/personal/instance/import",
        headers=fresh_headers,
        json={"data": bundle, "dry_run": False, "confirm": True, "mode": "merge"},
    )
    assert fresh_apply.status_code == 200, fresh_apply.text
    fresh_imported = fresh_apply.json()["data"]["imported"]
    assert fresh_imported["ledger"] == len(bundle["ledger"])
    assert fresh_imported["memory"] == 2
    assert fresh_imported["charter_versions"] == 1
    assert fresh_imported["companions"] == 1  # lin; default amy ensured
    assert fresh_imported["preferences"] == 1
    fresh_verify = (
        await client.get("/api/personal/ledger/verify", headers=fresh_headers)
    ).json()["data"]
    assert fresh_verify["verdict"] == "ledger_ok"
    assert fresh_verify["rows"] == len(bundle["ledger"]) + 2
    fresh_items = (
        await client.get("/api/personal/memory/items", headers=fresh_headers)
    ).json()["data"]
    assert fresh_items["total"] == 2
    assert all(
        item["status"] == "candidate"
        and item["trust_level"] == "untrusted"
        and item["tainted"] is True
        for item in fresh_items["items"]
    )


@pytest.mark.anyio
async def test_bundle_merge_failure_preserves_existing_state(merge_api, monkeypatch):
    client, ids, session = merge_api
    bundle = await _seed_source(client, ids)
    await _seed_target(client, ids, session)
    target_headers = _target_headers(ids)
    baseline_verify = (
        await client.get("/api/personal/ledger/verify", headers=target_headers)
    ).json()["data"]
    baseline_items = (
        await client.get("/api/personal/memory/items", headers=target_headers)
    ).json()["data"]
    baseline_charter = (
        await client.get("/api/personal/charter", headers=target_headers)
    ).json()["data"]
    baseline_companions = (
        await client.get("/api/personal/memory/companions", headers=target_headers)
    ).json()["data"]["items"]

    import src.personal.instance_bundle as bundle_mod

    async def boom(*args, **kwargs):
        raise RuntimeError("injected merge companion failure")

    monkeypatch.setattr(bundle_mod, "create_companion", boom)
    failed = await client.post(
        "/api/personal/instance/import",
        headers=target_headers,
        json={"data": bundle, "dry_run": False, "confirm": True, "mode": "merge"},
    )
    assert failed.status_code == 500

    verify = (
        await client.get("/api/personal/ledger/verify", headers=target_headers)
    ).json()["data"]
    assert verify["verdict"] == "ledger_ok"
    assert verify["rows"] == baseline_verify["rows"]
    items = (
        await client.get("/api/personal/memory/items", headers=target_headers)
    ).json()["data"]
    assert items["total"] == baseline_items["total"] == 2
    assert {item["text"] for item in items["items"]} == {"本地记忆", "重复记忆"}
    charter = (
        await client.get("/api/personal/charter", headers=target_headers)
    ).json()["data"]
    assert charter["charter"]["revision"] == baseline_charter["charter"]["revision"]
    assert "本地宪章" in charter["charter"]["content"]
    companions = (
        await client.get("/api/personal/memory/companions", headers=target_headers)
    ).json()["data"]["items"]
    assert {item["id"] for item in companions} == {
        item["id"] for item in baseline_companions
    }
    assert next(item for item in companions if item["id"] == "amy")["name"] == "TargetAmy"
    assert all(item["id"] != "lin" for item in companions)
    manifest = (
        await client.get("/api/personal/instance/manifest", headers=target_headers)
    ).json()["data"]
    assert manifest["preferences"]["theme"] == "dark"
    assert manifest["preferences"]["personal"] == {
        "actor": "本地用户",
        "timezone": "Asia/Shanghai",
    }
    assert "response" not in manifest["preferences"]
    async with session() as db:
        audits = (
            await db.execute(
                select(PluginAudit).where(
                    PluginAudit.tenant_id == ids["target_tenant"],
                    PluginAudit.action == "instance_merge",
                )
            )
        ).scalars().all()
        assert audits == []
        target = await db.get(User, ids["target"])
        assert target.preferences.get("theme") == "dark"
        assert target.preferences.get("api_token") == "local-secret"
        assert target.preferences.get("response") is None
        assert target.preferences.get("personal", {}).get("actor") == "本地用户"

    # after removing failure injection, merge can retry cleanly
    monkeypatch.undo()
    retry = await client.post(
        "/api/personal/instance/import",
        headers=target_headers,
        json={"data": bundle, "dry_run": False, "confirm": True, "mode": "merge"},
    )
    assert retry.status_code == 200, retry.text
    assert retry.json()["data"]["imported"]["memory"] == 1
    retry_items = (
        await client.get("/api/personal/memory/items", headers=target_headers)
    ).json()["data"]
    assert retry_items["total"] == 3
