"""PAOS Wave 3B：Agent MCP 工具网关协议、scope 准入、撤销与共享上下文测试。"""

from __future__ import annotations

import json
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


def _jwt(user_id: int) -> str:
    return jwt.encode({"sub": str(user_id), "tv": 0}, secret_key, algorithm=algorithm)


@pytest.fixture
async def mcp_api():
    schema = f"test_agent_mcp_{uuid.uuid4().hex[:8]}"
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
            tenant = Tenant(
                name=f"personal-mcp-{uuid.uuid4().hex[:6]}", mode="personal"
            )
            db.add(tenant)
            await db.flush()
            user = User(
                name=f"mcp-{uuid.uuid4().hex[:6]}",
                password=hash("x"),
                role_id=1,
                is_active=True,
                token_version=0,
                personal_tenant_id=tenant.id,
                preferences={"response": {"language": "zh"}},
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
            await db.commit()
            ids = {"user": user.id, "tenant": tenant.id, "name": user.name}
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, ids, session
    finally:
        app.dependency_overrides.pop(get_relation_db, None)
        await engine.dispose()
        async with admin_engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin_engine.dispose()


async def _issue(
    client, ids, *, scopes: list[str], session_id: str | None = None
) -> dict:
    resp = await client.post(
        "/api/agents/amy/delegations",
        headers={"Authorization": f"Bearer {_jwt(ids['user'])}"},
        json={
            "scopes": scopes,
            "ttl_seconds": 300,
            "session_id": session_id,
            "reason": "mcp test",
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


async def _rpc(client, agent_id: str, token: str | None, payload):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return await client.post(
        f"/api/agents/{agent_id}/mcp", headers=headers, json=payload
    )


@pytest.mark.anyio
async def test_mcp_protocol_tools_scope_and_shared_context(mcp_api):
    client, ids, session = mcp_api
    issued = await _issue(client, ids, scopes=["build:context", "pa:agent"])
    token = issued["token"]

    # card advertises MCP endpoint and tools without changing identity digest
    card = (
        await client.get("/api/agents/amy", headers={"Authorization": f"Bearer {_jwt(ids['user'])}"})
    ).json()["data"]
    assert card["mcp"]["endpoint"] == "/api/agents/amy/mcp"
    assert card["mcp"]["protocol_version"] == "2024-11-05"
    assert [tool["name"] for tool in card["mcp"]["tools"]] == [
        "agent_whoami",
        "read_context",
    ]
    assert card["mcp"]["tools"][1]["required_scope"] == "build:context"

    init_resp = await _rpc(
        client,
        "amy",
        token,
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
    )
    assert init_resp.status_code == 200, init_resp.text
    init = init_resp.json()
    assert init["jsonrpc"] == "2.0" and init["id"] == 1
    assert init["result"]["protocolVersion"] == "2024-11-05"
    assert init["result"]["serverInfo"]["name"] == "ametrine-agent"
    assert init["result"]["capabilities"]["tools"] == {"listChanged": False}

    listed = (
        await _rpc(
            client, "amy", token, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
        )
    ).json()
    names = [tool["name"] for tool in listed["result"]["tools"]]
    assert names == ["agent_whoami", "read_context"]
    assert all("inputSchema" in tool for tool in listed["result"]["tools"])

    whoami = (
        await _rpc(
            client,
            "amy",
            token,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "agent_whoami", "arguments": {}},
            },
        )
    ).json()
    who_result = whoami["result"]
    assert who_result["isError"] is False
    assert who_result["structuredContent"]["agent"]["id"] == "amy"
    assert who_result["structuredContent"]["delegation"]["jti"] == issued["jti"]
    assert json.loads(who_result["content"][0]["text"])["agent"]["id"] == "amy"

    context = (
        await _rpc(
            client,
            "amy",
            token,
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "read_context", "arguments": {"section": "now"}},
            },
        )
    ).json()
    context_result = context["result"]
    assert context_result["isError"] is False
    structured = context_result["structuredContent"]
    assert structured["user"] == ids["name"]
    assert "personal_context" in structured and "personal_events" in structured
    assert "recent_activity" not in structured  # section=now

    # build/context endpoint shares the same helper and response shape
    build_resp = await client.get(
        "/api/build/context?section=now",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert build_resp.status_code == 200, build_resp.text
    assert build_resp.json()["data"] == structured

    invalid_section = (
        await _rpc(
            client,
            "amy",
            token,
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "read_context", "arguments": {"section": "bogus"}},
            },
        )
    ).json()
    assert invalid_section["result"]["isError"] is True
    assert "invalid_section" in invalid_section["result"]["content"][0]["text"]

    notification = await _rpc(
        client, "amy", token, {"jsonrpc": "2.0", "method": "notifications/initialized"}
    )
    assert notification.status_code == 202

    unknown_method = (
        await _rpc(
            client, "amy", token, {"jsonrpc": "2.0", "id": 6, "method": "resources/list"}
        )
    ).json()
    assert unknown_method["error"]["code"] == -32601

    unknown_tool = (
        await _rpc(
            client,
            "amy",
            token,
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "delete_everything", "arguments": {}},
            },
        )
    ).json()
    assert unknown_tool["error"]["code"] == -32602

    async with session() as db:
        rows = (
            await db.execute(
                select(PluginAudit).where(
                    PluginAudit.tenant_id == ids["tenant"],
                    PluginAudit.profile == "agent-protocol",
                    PluginAudit.action == "agent_mcp_call",
                )
            )
        ).scalars().all()
    assert len(rows) >= 4
    assert all("personal" not in str(row.detail) for row in rows)


@pytest.mark.anyio
async def test_mcp_scope_denial_wrong_agent_and_revocation(mcp_api):
    client, ids, session = mcp_api
    narrow = await _issue(client, ids, scopes=["pa:agent"])
    token = narrow["token"]

    listed = (
        await _rpc(
            client, "amy", token, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        )
    ).json()
    assert [tool["name"] for tool in listed["result"]["tools"]] == ["agent_whoami"]

    denied = (
        await _rpc(
            client,
            "amy",
            token,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "read_context", "arguments": {}},
            },
        )
    ).json()
    result = denied["result"]
    assert result["isError"] is True
    assert result["content"][0]["text"] == "missing_scope: build:context"
    assert "structuredContent" not in result
    assert ids["name"] not in json.dumps(denied)

    # wrong agent path rejects a token issued for amy
    wrong_agent = await _rpc(
        client,
        "lin",
        token,
        {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
    )
    assert wrong_agent.status_code == 403

    missing = await client.post(
        "/api/agents/amy/mcp",
        json={"jsonrpc": "2.0", "id": 4, "method": "tools/list"},
    )
    assert missing.status_code == 401

    revoked = await client.delete(
        f"/api/agents/amy/delegations/{narrow['jti']}",
        headers={"Authorization": f"Bearer {_jwt(ids['user'])}"},
    )
    assert revoked.status_code == 200
    after_revoke = await _rpc(
        client, "amy", token, {"jsonrpc": "2.0", "id": 5, "method": "tools/list"}
    )
    assert after_revoke.status_code == 401

    async with session() as db:
        denied_rows = (
            await db.execute(
                select(PluginAudit).where(
                    PluginAudit.tenant_id == ids["tenant"],
                    PluginAudit.profile == "agent-protocol",
                    PluginAudit.status == "denied",
                )
            )
        ).scalars().all()
    assert any(
        row.detail.get("error") == "missing_scope"
        and row.detail.get("required_scope") == "build:context"
        for row in denied_rows
    )
