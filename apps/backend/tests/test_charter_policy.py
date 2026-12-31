"""个人宪章结构化委托政策：校验、哈希/版本与 Agent 委托/卡片联动测试。"""

from __future__ import annotations

import uuid

import httpx
import pytest
from jose import jwt
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from main import app
from src.client import get_relation_db
from src.config import algorithm, postgre_addr, secret_key
from src.models import Base, PersonalCompanion, Role, Tenant, TenantMember, User
from src.personal.charter import (
    DEFAULT_CHARTER_POLICY,
    charter_sha256,
    normalize_charter_policy,
)


def _jwt(user_id: int) -> str:
    return jwt.encode({"sub": str(user_id), "tv": 0}, secret_key, algorithm=algorithm)


@pytest.fixture
async def charter_api():
    schema = f"test_charter_policy_{uuid.uuid4().hex[:8]}"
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
            tenant = Tenant(name=f"charter-{uuid.uuid4().hex[:6]}", mode="personal")
            db.add(tenant)
            await db.flush()
            user = User(
                name=f"charter-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=1,
                is_active=True,
                token_version=0,
                personal_tenant_id=tenant.id,
                tenant_id=tenant.id,
                preferences={},
            )
            db.add(user)
            await db.flush()
            db.add_all(
                [
                    TenantMember(tenant_id=tenant.id, user_id=user.id, role="owner"),
                    PersonalCompanion(
                        tenant_id=tenant.id,
                        companion_id="amy",
                        name="Amy",
                        tagline="charter policy",
                        color="rose",
                    ),
                ]
            )
            await db.commit()
            ids = {"user": user.id, "tenant": tenant.id}
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, ids
    finally:
        app.dependency_overrides.pop(get_relation_db, None)
        await engine.dispose()
        async with admin_engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin_engine.dispose()


@pytest.mark.anyio
async def test_charter_policy_validation_hash_and_versions(charter_api):
    client, ids = charter_api
    headers = {"Authorization": f"Bearer {_jwt(ids['user'])}"}
    content = "我的目标：保持透明与可验证。"
    assert (await client.get("/api/personal/charter")).status_code == 401

    policy = {
        "delegation_enabled": True,
        "allowed_scopes": ["build:context", "pa:agent", "build:context"],
        "max_delegation_ttl_seconds": 120,
        "max_active_delegations_per_agent": 1,
        "require_delegation_reason": True,
    }
    created = await client.put(
        "/api/personal/charter",
        headers=headers,
        json={"content": content, "note": "初版", "base_revision": 0, "policy": policy},
    )
    assert created.status_code == 200, created.text
    data = created.json()["data"]
    assert data["revision"] == 1
    assert data["policy"] == {
        "delegation_enabled": True,
        "allowed_scopes": ["build:context", "pa:agent"],
        "max_delegation_ttl_seconds": 120,
        "max_active_delegations_per_agent": 1,
        "require_delegation_reason": True,
    }
    assert data["sha256"] == charter_sha256(content, data["policy"])
    assert data["sha256"] != charter_sha256(content)

    view = await client.get("/api/personal/charter", headers=headers)
    assert view.status_code == 200
    assert view.json()["data"]["charter"]["policy"] == data["policy"]

    # 同一正文/政策重复保存 409；仅改政策也会生成新版本与不同哈希。
    same = await client.put(
        "/api/personal/charter",
        headers=headers,
        json={"content": content, "note": "", "base_revision": 1, "policy": policy},
    )
    assert same.status_code == 409
    changed_policy = {**policy, "max_delegation_ttl_seconds": 600}
    v2 = await client.put(
        "/api/personal/charter",
        headers=headers,
        json={
            "content": content,
            "note": "放宽 TTL",
            "base_revision": 1,
            "policy": changed_policy,
        },
    )
    assert v2.status_code == 200, v2.text
    v2_data = v2.json()["data"]
    assert v2_data["revision"] == 2
    assert v2_data["sha256"] != data["sha256"]
    assert v2_data["policy"]["max_delegation_ttl_seconds"] == 600

    for bad_policy in (
        {"unknown_field": True},
        {"allowed_scopes": ["*"]},
        {"allowed_scopes": ["build:gateway"]},
        {"max_delegation_ttl_seconds": 30},
        {"max_delegation_ttl_seconds": 9000},
        {"max_active_delegations_per_agent": 0},
        {"delegation_enabled": "yes"},
    ):
        resp = await client.put(
            "/api/personal/charter",
            headers=headers,
            json={
                "content": "新正文",
                "note": "",
                "base_revision": 2,
                "policy": bad_policy,
            },
        )
        assert resp.status_code == 422, (bad_policy, resp.text)

    # 默认政策存储为空对象且哈希沿用正文哈希。
    default_res = await client.put(
        "/api/personal/charter",
        headers=headers,
        json={
            "content": "默认政策正文",
            "note": "默认",
            "base_revision": 2,
            "policy": DEFAULT_CHARTER_POLICY.model_dump(),
        },
    )
    assert default_res.status_code == 200, default_res.text
    default_data = default_res.json()["data"]
    assert default_data["sha256"] == charter_sha256("默认政策正文")
    assert default_data["policy"] == DEFAULT_CHARTER_POLICY.model_dump()
    assert normalize_charter_policy(None) == DEFAULT_CHARTER_POLICY


@pytest.mark.anyio
async def test_charter_policy_enforced_on_agent_delegation_and_card(charter_api):
    client, ids = charter_api
    headers = {"Authorization": f"Bearer {_jwt(ids['user'])}"}
    content = "委托边界：只给最小上下文权限。"
    policy = {
        "delegation_enabled": True,
        "allowed_scopes": ["build:context"],
        "max_delegation_ttl_seconds": 120,
        "max_active_delegations_per_agent": 1,
        "require_delegation_reason": True,
    }
    saved = await client.put(
        "/api/personal/charter",
        headers=headers,
        json={"content": content, "note": "边界", "base_revision": 0, "policy": policy},
    )
    assert saved.status_code == 200, saved.text
    rev = saved.json()["data"]["revision"]

    card = await client.get("/api/agents/amy", headers=headers)
    assert card.status_code == 200, card.text
    card_data = card.json()["data"]
    assert card_data["allowed_scopes"] == ["build:context"]
    assert card_data["max_ttl_seconds"] == 120

    def fail_scopes(status=403):
        return status

    resp = await client.post(
        "/api/agents/amy/delegations",
        headers=headers,
        json={"scopes": ["pa:agent"], "ttl_seconds": 60, "reason": "x"},
    )
    assert resp.status_code == 403 and "个人宪章" in resp.text
    resp = await client.post(
        "/api/agents/amy/delegations",
        headers=headers,
        json={"scopes": ["build:context"], "ttl_seconds": 121, "reason": "x"},
    )
    assert resp.status_code == 422
    resp = await client.post(
        "/api/agents/amy/delegations",
        headers=headers,
        json={"scopes": ["build:context"], "ttl_seconds": 60},
    )
    assert resp.status_code == 422
    issued = await client.post(
        "/api/agents/amy/delegations",
        headers=headers,
        json={"scopes": ["build:context"], "ttl_seconds": 120, "reason": "检查上下文"},
    )
    assert issued.status_code == 200, issued.text
    jti = issued.json()["data"]["jti"]

    # 活跃委托上限 1：第二条 409；撤销后可再签。
    blocked = await client.post(
        "/api/agents/amy/delegations",
        headers=headers,
        json={"scopes": ["build:context"], "ttl_seconds": 60, "reason": "第二条"},
    )
    assert blocked.status_code == 409
    revoked = await client.delete(
        f"/api/agents/amy/delegations/{jti}", headers=headers
    )
    assert revoked.status_code == 200
    again = await client.post(
        "/api/agents/amy/delegations",
        headers=headers,
        json={"scopes": ["build:context"], "ttl_seconds": 60, "reason": "再签"},
    )
    assert again.status_code == 200

    # 关闭委托：卡片无可用 scope，签发 403。
    disabled = await client.put(
        "/api/personal/charter",
        headers=headers,
        json={
            "content": content,
            "note": "关闭委托",
            "base_revision": rev,
            "policy": {**policy, "delegation_enabled": False},
        },
    )
    assert disabled.status_code == 200, disabled.text
    closed_card = await client.get("/api/agents/amy", headers=headers)
    assert closed_card.json()["data"]["allowed_scopes"] == []
    closed_issue = await client.post(
        "/api/agents/amy/delegations",
        headers=headers,
        json={"scopes": ["build:context"], "ttl_seconds": 60, "reason": "x"},
    )
    assert closed_issue.status_code == 403
    assert "关闭代理委托" in closed_issue.text
