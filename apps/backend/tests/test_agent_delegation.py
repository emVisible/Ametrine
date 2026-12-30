"""PAOS Wave 3A：Agent Card、按 agent 委托能力令牌与 required_agent_id 强制测试。"""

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
from src.models import Base, PluginAudit, Role, Tenant, TenantMember, User
from src.utils.security import hash


def _token(user_id: int) -> str:
    return jwt.encode({"sub": str(user_id), "tv": 0}, secret_key, algorithm=algorithm)


@pytest.fixture
async def agent_api():
    schema = f"test_agent_delegation_{uuid.uuid4().hex[:8]}"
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
            knowledge = Tenant(name=f"knowledge-{uuid.uuid4().hex[:6]}", mode="knowledge")
            db.add(knowledge)
            await db.flush()
            users = []
            tenants = []
            for index in range(2):
                tenant = Tenant(
                    name=f"personal-agent-{index}-{uuid.uuid4().hex[:6]}",
                    mode="personal",
                )
                db.add(tenant)
                await db.flush()
                user = User(
                    name=f"agent-{index}-{uuid.uuid4().hex[:6]}",
                    password=hash("x"),
                    role_id=1,
                    is_active=True,
                    token_version=0,
                    personal_tenant_id=tenant.id,
                    preferences={},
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
            knowledge_user = User(
                name=f"agent-knowledge-{uuid.uuid4().hex[:6]}",
                password=hash("x"),
                role_id=1,
                is_active=True,
                token_version=0,
            )
            db.add(knowledge_user)
            await db.flush()
            db.add(
                TenantMember(
                    tenant_id=knowledge.id,
                    user_id=knowledge_user.id,
                    role="member",
                    clearance="restricted",
                )
            )
            await db.commit()
            ids = {
                "user": users[0].id,
                "other": users[1].id,
                "tenant": tenants[0].id,
                "other_tenant": tenants[1].id,
                "knowledge": knowledge_user.id,
            }
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, ids, session
    finally:
        app.dependency_overrides.pop(get_relation_db, None)
        await engine.dispose()
        async with admin_engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin_engine.dispose()


def _headers(user_id: int) -> dict[str, str]:
    return {"Authorization": f"Bearer {_token(user_id)}"}


@pytest.mark.anyio
async def test_agent_cards_delegation_constraints_and_self_identity(agent_api):
    client, ids, _session = agent_api
    headers = _headers(ids["user"])

    listed = await client.get("/api/agents", headers=headers)
    assert listed.status_code == 200, listed.text
    items = listed.json()["data"]["items"]
    by_id = {item["id"]: item for item in items}
    assert "amy" in by_id
    amy = by_id["amy"]
    assert amy["role"] == "default" and amy["status"] == "active"
    assert amy["tenant_id"] == ids["tenant"]
    assert amy["allowed_scopes"] == ["pa:agent", "build:context", "build:project"]
    assert amy["allowed_audiences"] == ["build.runtime"]
    assert amy["max_ttl_seconds"] == 7200
    assert len(amy["card_sha256"]) == 64
    assert amy["active_delegations"] == 0

    created = await client.post(
        "/api/personal/memory/companions",
        headers=headers,
        json={"id": "lin", "name": "Lin", "tagline": "温柔", "color": "sky"},
    )
    assert created.status_code == 200, created.text
    cards = {
        item["id"]: item
        for item in (await client.get("/api/agents", headers=headers)).json()["data"]["items"]
    }
    assert cards["lin"]["role"] == "companion" and cards["lin"]["status"] == "active"

    # constraints: scope / wildcard / ttl / audience
    for body, expected in [
        ({"scopes": ["*"], "ttl_seconds": 60}, 422),
        ({"scopes": ["build:gateway"], "ttl_seconds": 60}, 403),
        ({"scopes": ["pa:agent"], "ttl_seconds": 7201}, 422),
        ({"scopes": ["pa:agent"], "ttl_seconds": 0}, 422),
        ({"scopes": ["pa:agent"], "audience": "other", "ttl_seconds": 60}, 403),
    ]:
        resp = await client.post(
            "/api/agents/amy/delegations", headers=headers, json=body
        )
        assert resp.status_code == expected, (body, resp.status_code, resp.text)

    missing = await client.post(
        "/api/agents/nobody/delegations",
        headers=headers,
        json={"scopes": ["pa:agent"], "ttl_seconds": 60},
    )
    assert missing.status_code == 404

    # archived companion cannot issue new delegations
    archived = await client.patch(
        "/api/personal/memory/companions/lin",
        headers=headers,
        json={"archived": True},
    )
    assert archived.status_code == 200, archived.text
    archived_issue = await client.post(
        "/api/agents/lin/delegations",
        headers=headers,
        json={"scopes": ["build:context"], "ttl_seconds": 60},
    )
    assert archived_issue.status_code == 409
    archived_card = (
        await client.get("/api/agents/lin", headers=headers)
    ).json()["data"]
    assert archived_card["status"] == "archived"

    issued = await client.post(
        "/api/agents/amy/delegations",
        headers=headers,
        json={
            "scopes": ["pa:agent", "build:context"],
            "ttl_seconds": 3600,
            "session_id": "session-abc",
            "reason": "run nightly task",
        },
    )
    assert issued.status_code == 200, issued.text
    payload = issued.json()["data"]
    assert payload["token"].startswith("cap_")
    assert payload["agent_id"] == "amy"
    assert payload["act"] == [
        {"type": "instance", "id": str(ids["tenant"])},
        {"type": "agent", "id": "amy"},
    ]
    assert payload["scopes"] == ["pa:agent", "build:context"]
    assert payload["audience"] == "build.runtime"
    assert payload["card_sha256"] == amy["card_sha256"]

    # delegated token can self-introspect only as its agent
    me = await client.get(
        "/api/agents/amy/me",
        headers={"Authorization": f"Bearer {payload['token']}"},
    )
    assert me.status_code == 200, me.text
    me_data = me.json()["data"]
    assert me_data["agent"]["id"] == "amy"
    assert me_data["instance"]["tenant_id"] == ids["tenant"]
    assert me_data["delegation"]["jti"] == payload["jti"]
    assert me_data["delegation"]["scopes"] == ["pa:agent", "build:context"]

    wrong_agent = await client.get(
        "/api/agents/lin/me",
        headers={"Authorization": f"Bearer {payload['token']}"},
    )
    assert wrong_agent.status_code == 403

    # Real action boundary: build:context token works; token without scope does not.
    build_context = await client.get(
        "/api/build/context?section=now",
        headers={"Authorization": f"Bearer {payload['token']}"},
    )
    assert build_context.status_code == 200, build_context.text
    narrow = await client.post(
        "/api/agents/amy/delegations",
        headers=headers,
        json={"scopes": ["pa:agent"], "ttl_seconds": 60},
    )
    assert narrow.status_code == 200
    denied_context = await client.get(
        "/api/build/context?section=now",
        headers={"Authorization": f"Bearer {narrow.json()['data']['token']}"},
    )
    assert denied_context.status_code == 401

    # Card active count increments and non-personal tenant is rejected.
    card_after = (await client.get("/api/agents", headers=headers)).json()["data"]["items"]
    assert next(item for item in card_after if item["id"] == "amy")["active_delegations"] == 2
    forbidden = await client.get("/api/agents", headers=_headers(ids["knowledge"]))
    assert forbidden.status_code in (400, 403)
    other_cards = (await client.get("/api/agents", headers=_headers(ids["other"]))).json()["data"]["items"]
    assert [item["id"] for item in other_cards] == ["amy"]
    other_issue = await client.post(
        "/api/agents/amy/delegations",
        headers=_headers(ids["other"]),
        json={"scopes": ["pa:agent"], "ttl_seconds": 60},
    )
    assert other_issue.status_code == 200
    # cross-tenant revoke/list is not visible
    cross_revoke = await client.delete(
        f"/api/agents/amy/delegations/{payload['jti']}",
        headers=_headers(ids["other"]),
    )
    assert cross_revoke.status_code == 404


@pytest.mark.anyio
async def test_parent_child_chain_revoke_and_audit(agent_api):
    client, ids, session = agent_api
    headers = _headers(ids["user"])

    root = (
        await client.post(
            "/api/agents/amy/delegations",
            headers=headers,
            json={"scopes": ["build:context"], "ttl_seconds": 3600},
        )
    ).json()["data"]
    child = await client.post(
        "/api/agents/amy/delegations",
        headers=headers,
        json={
            "scopes": ["build:context"],
            "ttl_seconds": 3600,
            "parent_jti": root["jti"],
        },
    )
    assert child.status_code == 200, child.text
    child_data = child.json()["data"]
    assert child_data["parent_jti"] == root["jti"]
    assert child_data["act"][:2] == [
        {"type": "instance", "id": str(ids["tenant"])},
        {"type": "agent", "id": "amy"},
    ]
    assert child_data["act"][-1] == {"type": "delegation", "id": root["jti"]}
    assert child_data["expires_at"] <= root["expires_at"]

    # child cannot escalate parent scope
    escalate = await client.post(
        "/api/agents/amy/delegations",
        headers=headers,
        json={
            "scopes": ["pa:agent"],
            "ttl_seconds": 60,
            "parent_jti": root["jti"],
        },
    )
    assert escalate.status_code == 403

    # parent from another agent/tenant/kind is rejected
    other_headers = _headers(ids["other"])
    other_root = (
        await client.post(
            "/api/agents/amy/delegations",
            headers=other_headers,
            json={"scopes": ["build:context"], "ttl_seconds": 60},
        )
    ).json()["data"]
    cross_parent = await client.post(
        "/api/agents/amy/delegations",
        headers=headers,
        json={
            "scopes": ["build:context"],
            "ttl_seconds": 60,
            "parent_jti": other_root["jti"],
        },
    )
    assert cross_parent.status_code == 403
    missing_parent = await client.post(
        "/api/agents/amy/delegations",
        headers=headers,
        json={
            "scopes": ["build:context"],
            "ttl_seconds": 60,
            "parent_jti": "no-such-jti",
        },
    )
    assert missing_parent.status_code == 404

    listed = (
        await client.get("/api/agents/amy/delegations", headers=headers)
    ).json()["data"]["items"]
    assert {item["jti"] for item in listed} >= {root["jti"], child_data["jti"]}
    assert all(item["status"] == "active" for item in listed)

    # revoke root -> child fails immediately via parent chain
    revoked = await client.delete(
        f"/api/agents/amy/delegations/{root['jti']}", headers=headers
    )
    assert revoked.status_code == 200
    assert revoked.json()["data"]["revoked"] is True
    for token in (root["token"], child_data["token"]):
        resp = await client.get(
            "/api/agents/amy/me",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 401

    # issue two more and revoke all
    again_root = (
        await client.post(
            "/api/agents/amy/delegations",
            headers=headers,
            json={"scopes": ["build:context"], "ttl_seconds": 120},
        )
    ).json()["data"]
    again_child = (
        await client.post(
            "/api/agents/amy/delegations",
            headers=headers,
            json={
                "scopes": ["build:context"],
                "ttl_seconds": 120,
                "parent_jti": again_root["jti"],
            },
        )
    ).json()["data"]
    revoked_all = await client.delete("/api/agents/amy/delegations", headers=headers)
    assert revoked_all.status_code == 200
    assert revoked_all.json()["data"]["revoked"] >= 2
    active = (
        await client.get("/api/agents/amy/delegations", headers=headers)
    ).json()["data"]["items"]
    assert active == []
    history = (
        await client.get(
            "/api/agents/amy/delegations?include_revoked=true", headers=headers
        )
    ).json()["data"]["items"]
    assert {item["jti"]: item["status"] for item in history}[again_root["jti"]] == "revoked"
    assert {item["jti"]: item["status"] for item in history}[again_child["jti"]] == "revoked"
    for token in (again_root["token"], again_child["token"]):
        resp = await client.get(
            "/api/agents/amy/me",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 401

    # audit trail records issue/revoke/revoke_all
    async with session() as db:
        actions = set(
            (
                await db.execute(
                    select(PluginAudit.action).where(
                        PluginAudit.tenant_id == ids["tenant"],
                        PluginAudit.profile == "capability",
                    )
                )
            ).scalars().all()
        )
    assert {
        "agent_delegation_issue",
        "agent_delegation_revoke",
        "agent_delegation_revoke_all",
    } <= actions
