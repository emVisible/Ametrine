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
from src.models import (
    Base,
    BuildWorkspace,
    PaProjectUnderstanding,
    PluginAudit,
    Role,
    Tenant,
    TenantMember,
    User,
)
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
    client,
    ids,
    *,
    scopes: list[str],
    session_id: str | None = None,
    workspace_id: str | None = None,
) -> dict:
    resp = await client.post(
        "/api/agents/amy/delegations",
        headers={"Authorization": f"Bearer {_jwt(ids['user'])}"},
        json={
            "scopes": scopes,
            "ttl_seconds": 300,
            "session_id": session_id,
            "workspace_id": workspace_id,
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
        "list_understanding",
    ]
    assert card["mcp"]["tools"][1]["required_scope"] == "build:context"
    assert card["mcp"]["tools"][2]["required_scope"] == "build:context"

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
    assert names == ["agent_whoami", "read_context", "list_understanding"]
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


@pytest.mark.anyio
async def test_mcp_list_understanding_is_workspace_bound_and_fresh_only(mcp_api):
    client, ids, session = mcp_api
    async with session() as db:
        ws = BuildWorkspace(
            tenant_id=ids["tenant"],
            user_id=ids["user"],
            name="MCP 项目",
            path=f"/tmp/mcp-{uuid.uuid4().hex[:8]}",
            root_path=f"/tmp/mcp-{uuid.uuid4().hex[:8]}",
            slug=f"mcp-{uuid.uuid4().hex[:8]}",
        )
        db.add(ws)
        await db.flush()
        db.add_all(
            [
                PaProjectUnderstanding(
                    workspace_id=ws.id,
                    kind="domain_rule",
                    text="交付物带水印",
                    scope={"type": "topic", "value": "交付"},
                    evidence=[{"type": "note", "note": "客户邮件"}],
                    depends_on=[],
                    status="active",
                    verification="evidenced",
                    origin="manual",
                ),
                PaProjectUnderstanding(
                    workspace_id=ws.id,
                    kind="gotcha",
                    text="候选不应返回",
                    scope={"type": "repo", "value": "repo"},
                    evidence=[],
                    depends_on=[],
                    status="candidate",
                    verification="inferred",
                    origin="llm",
                ),
                PaProjectUnderstanding(
                    workspace_id=ws.id,
                    kind="invariant",
                    text="过期依赖不应返回",
                    scope={"type": "repo", "value": "repo"},
                    evidence=[],
                    depends_on=[{"path": "missing.txt", "sha256": "deadbeef"}],
                    status="active",
                    verification="evidenced",
                    origin="manual",
                ),
            ]
        )
        await db.commit()
        ws_id = str(ws.id)

    no_ws = await _issue(client, ids, scopes=["build:context"])
    missing = (
        await _rpc(
            client,
            "amy",
            no_ws["token"],
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "list_understanding", "arguments": {}},
            },
        )
    ).json()
    assert missing["result"]["isError"] is True
    assert "missing_workspace_scope" in missing["result"]["content"][0]["text"]

    scoped = await _issue(
        client, ids, scopes=["build:context"], workspace_id=ws_id
    )
    ok = (
        await _rpc(
            client,
            "amy",
            scoped["token"],
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "list_understanding", "arguments": {"limit": 10}},
            },
        )
    ).json()
    result = ok["result"]
    assert result["isError"] is False
    structured = result["structuredContent"]
    assert structured["workspace_id"] == ws_id
    assert structured["project_name"] == "MCP 项目"
    assert structured["count"] == 1
    item = structured["understanding"][0]
    assert item["text"] == "交付物带水印"
    assert item["evidence"] == [{"type": "note", "note": "客户邮件"}]
    dumped = json.dumps(structured, ensure_ascii=False)
    assert "候选不应返回" not in dumped and "过期依赖不应返回" not in dumped

    invalid = (
        await _rpc(
            client,
            "amy",
            scoped["token"],
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "list_understanding", "arguments": {"limit": 0}},
            },
        )
    ).json()
    assert invalid["result"]["isError"] is True
    assert "invalid_limit" in invalid["result"]["content"][0]["text"]

    wrong_scope = await _issue(
        client, ids, scopes=["pa:agent"], workspace_id=ws_id
    )
    denied = (
        await _rpc(
            client,
            "amy",
            wrong_scope["token"],
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "list_understanding", "arguments": {}},
            },
        )
    ).json()
    assert denied["result"]["isError"] is True
    assert "missing_scope: build:context" in denied["result"]["content"][0]["text"]


@pytest.mark.anyio
async def test_mcp_delegation_activates_rls_tenant_context(mcp_api, monkeypatch):
    client, ids, _session = mcp_api
    called: list[tuple[int | None, bool]] = []

    async def fake_activate(_db, tenant_id=None, *, bypass=False):
        called.append((tenant_id, bypass))

    monkeypatch.setattr("src.rls.activate_rls_tenant", fake_activate)
    issued = await _issue(client, ids, scopes=["build:context"])
    called.clear()
    resp = await _rpc(
        client,
        "amy",
        issued["token"],
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    assert resp.status_code == 200, resp.text
    assert (ids["tenant"], False) in called
