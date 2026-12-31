"""公网 A2A：显式发布、Ed25519 签名 Agent Card/公钥发布与无状态 JSON-RPC 握手测试。"""

from __future__ import annotations

import base64
import json
import uuid

import httpx
import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from jose import jwt
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from main import app
from src.a2a.signing import canonical_card_bytes, verify_agent_card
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


def _jwt(user_id: int) -> str:
    return jwt.encode({"sub": str(user_id), "tv": 0}, secret_key, algorithm=algorithm)


def _decode_b64url(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


@pytest.fixture
async def a2a_api():
    schema = f"test_a2a_public_{uuid.uuid4().hex[:8]}"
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
                name=f"personal-a2a-{uuid.uuid4().hex[:6]}", mode="personal"
            )
            db.add(tenant)
            await db.flush()
            user = User(
                name=f"a2a-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=1,
                is_active=True,
                token_version=0,
                personal_tenant_id=tenant.id,
                preferences={},
            )
            other_tenant = Tenant(
                name=f"personal-a2a-other-{uuid.uuid4().hex[:6]}", mode="personal"
            )
            db.add_all([user, other_tenant])
            await db.flush()
            db.add_all(
                [
                    TenantMember(
                        tenant_id=tenant.id, user_id=user.id, role="owner"
                    ),
                    PersonalCompanion(
                        tenant_id=tenant.id,
                        companion_id="amy",
                        name="Amy",
                        tagline="公开测试助手",
                        color="rose",
                    ),
                    PersonalCompanion(
                        tenant_id=tenant.id,
                        companion_id="lin",
                        name="Lin",
                        tagline="已归档",
                        color="sky",
                        archived_at=func.now(),
                    ),
                ]
            )
            await db.commit()
            ids = {"user": user.id, "name": user.name, "tenant": tenant.id}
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


@pytest.mark.anyio
async def test_a2a_publication_opt_in_signed_card_keys_and_well_known(a2a_api):
    client, ids, session = a2a_api
    headers = {"Authorization": f"Bearer {_jwt(ids['user'])}"}

    assert (await client.get("/api/a2a/publications")).status_code == 401
    assert (
        await client.post("/api/a2a/publications", json={"agent_id": "amy"})
    ).status_code == 401

    unknown = await client.post(
        "/api/a2a/publications", headers=headers, json={"agent_id": "nobody"}
    )
    assert unknown.status_code == 404
    archived = await client.post(
        "/api/a2a/publications", headers=headers, json={"agent_id": "lin"}
    )
    assert archived.status_code == 409

    published = await client.post(
        "/api/a2a/publications", headers=headers, json={"agent_id": "amy"}
    )
    assert published.status_code == 200, published.text
    pub = published.json()["data"]
    public_id = pub["public_id"]
    assert public_id.startswith("a2a_")
    assert pub["agent_id"] == "amy" and pub["enabled"] is True
    assert pub["card_url"] == f"/api/a2a/agents/{public_id}/agent-card"
    assert pub["card_well_known_url"] == f"/.well-known/agent-card/{public_id}.json"
    assert pub["rpc_url"] == f"/api/a2a/agents/{public_id}/rpc"
    assert pub["public_keys_url"] == "/api/a2a/keys"
    assert pub["signature_algorithm"] == "Ed25519"
    assert pub["key_id"].startswith("a2a-")
    assert len(pub["card_sha256"]) == 64

    # publish is idempotent and keeps the same opaque public id
    again = await client.post(
        "/api/a2a/publications", headers=headers, json={"agent_id": "amy"}
    )
    assert again.status_code == 200
    assert again.json()["data"]["public_id"] == public_id
    listed = await client.get("/api/a2a/publications", headers=headers)
    assert listed.status_code == 200
    assert listed.json()["data"]["total"] == 1
    assert listed.json()["data"]["items"][0]["public_id"] == public_id

    # public card is raw JSON (no Ametrine envelope), no auth, no private ids
    card_resp = await client.get(f"/api/a2a/agents/{public_id}/agent-card")
    assert card_resp.status_code == 200
    card = card_resp.json()
    assert card["format"] == "ametrine.a2a.agent_card.v1"
    assert card["protocol"] == "a2a" and card["conformance"] == "public-handshake-subset"
    assert card["name"] == "Amy" and card["description"] == "公开测试助手"
    assert card["capabilities"] == {
        "streaming": False,
        "pushNotifications": False,
        "stateTransitionHistory": False,
        "publicHandshakeOnly": True,
    }
    assert card["skills"][0]["id"] == "public-handshake"
    assert card["url"] == f"/api/a2a/agents/{public_id}/rpc"
    signature = card["signature"]
    assert signature["algorithm"] == "Ed25519"
    assert signature["kid"] == pub["key_id"]
    assert verify_agent_card(card) is True
    dumped = json.dumps(card, ensure_ascii=False)
    for hidden in (ids["name"], "user_id", "tenant_id", "password"):
        assert hidden not in dumped
    assert "tenant" not in card and "user" not in card

    # well-known aliases return the same signed card raw
    for path in (
        f"/api/a2a/agents/{public_id}/.well-known/agent-card.json",
        f"/.well-known/agent-card/{public_id}.json",
    ):
        resp = await client.get(path)
        assert resp.status_code == 200, path
        assert resp.json() == card
    assert card_resp.headers.get("cache-control") == "no-store"

    # public key publication verifies the detached Ed25519 signature offline
    keys_resp = await client.get("/api/a2a/keys")
    assert keys_resp.status_code == 200
    keys = keys_resp.json()
    assert keys["format"] == "ametrine.a2a.keys.v1"
    jwk = keys["keys"][0]
    assert jwk["kty"] == "OKP" and jwk["crv"] == "Ed25519"
    assert jwk["kid"] == signature["kid"] and jwk["use"] == "sig"
    assert (await client.get("/.well-known/a2a-keys.json")).json() == keys
    public_key = Ed25519PublicKey.from_public_bytes(_decode_b64url(jwk["x"]))
    body = {key: value for key, value in card.items() if key != "signature"}
    payload = canonical_card_bytes(body)
    public_key.verify(_decode_b64url(signature["value"]), payload)
    tampered = {**body, "name": "Evil"}
    with pytest.raises(InvalidSignature):
        public_key.verify(
            _decode_b64url(signature["value"]), canonical_card_bytes(tampered)
        )

    # disabling removes public access immediately; re-publishing reuses public id
    disabled = await client.delete(
        f"/api/a2a/publications/{pub['id']}", headers=headers
    )
    assert disabled.status_code == 200
    assert disabled.json()["data"]["enabled"] is False
    assert (await client.get(f"/api/a2a/agents/{public_id}/agent-card")).status_code == 404
    assert (await client.get(f"/.well-known/agent-card/{public_id}.json")).status_code == 404
    assert (
        await client.get("/api/a2a/publications", headers=headers)
    ).json()["data"]["items"][0]["enabled"] is False
    assert (
        await client.delete(
            f"/api/a2a/publications/{pub['id']}", headers=headers
        )
    ).status_code == 200
    republished = await client.post(
        "/api/a2a/publications", headers=headers, json={"agent_id": "amy"}
    )
    assert republished.status_code == 200
    assert republished.json()["data"]["public_id"] == public_id
    assert republished.json()["data"]["enabled"] is True

    async with session() as db:
        actions = set(
            (
                await db.execute(
                    select(PluginAudit.action).where(PluginAudit.profile == "a2a")
                )
            ).scalars().all()
        )
    assert {
        "a2a_publication_publish",
        "a2a_publication_disable",
        "a2a_publication_enable",
    } <= actions


@pytest.mark.anyio
async def test_a2a_public_rpc_handshake_validation_and_no_side_effects(a2a_api):
    client, ids, session = a2a_api
    headers = {"Authorization": f"Bearer {_jwt(ids['user'])}"}
    published = (
        await client.post(
            "/api/a2a/publications", headers=headers, json={"agent_id": "amy"}
        )
    ).json()["data"]
    public_id = published["public_id"]
    rpc_url = f"/api/a2a/agents/{public_id}/rpc"
    async with session() as db:
        audits_before = int(
            await db.scalar(select(func.count()).select_from(PluginAudit)) or 0
        )

    structured = await client.post(
        rpc_url,
        json={
            "jsonrpc": "2.0",
            "id": "req-1",
            "method": "message/send",
            "params": {
                "message": {
                    "role": "user",
                    "parts": [{"kind": "text", "text": "你好，你能做什么？"}],
                }
            },
        },
    )
    assert structured.status_code == 200, structured.text
    payload = structured.json()
    assert payload["jsonrpc"] == "2.0" and payload["id"] == "req-1"
    result = payload["result"]
    assert result["role"] == "agent"
    assert result["messageId"]
    reply_text = result["parts"][0]["text"]
    assert "公网 A2A 握手" in reply_text and "Amy" in reply_text
    assert "不访问个人记忆" in reply_text and "跨实例委托" in reply_text
    assert result["metadata"] == {
        "mode": "public_handshake",
        "public_id": public_id,
        "requires_delegation": True,
        "supported_methods": ["message/send"],
        "skills": ["public-handshake"],
    }
    assert ids["name"] not in json.dumps(result, ensure_ascii=False)

    # shorthand string message is accepted; still deterministic public-only handshake
    shorthand = await client.post(
        rpc_url,
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "message/send",
            "params": {"message": "card?"},
        },
    )
    assert shorthand.status_code == 200
    assert shorthand.json()["result"]["metadata"]["mode"] == "public_handshake"

    # notification (no id) -> 202 with no body mutation
    notification = await client.post(
        rpc_url,
        json={"jsonrpc": "2.0", "method": "message/send", "params": {}},
    )
    assert notification.status_code == 202

    bad_request = await client.post(rpc_url, json={"jsonrpc": "1.0", "id": 3, "method": "message/send"})
    assert bad_request.json()["error"]["code"] == -32600
    unknown_method = await client.post(
        rpc_url, json={"jsonrpc": "2.0", "id": 4, "method": "tasks/send"}
    )
    assert unknown_method.json()["error"]["code"] == -32601
    missing_message = await client.post(
        rpc_url, json={"jsonrpc": "2.0", "id": 5, "method": "message/send", "params": {}}
    )
    assert missing_message.json()["error"]["code"] == -32602
    empty_text = await client.post(
        rpc_url,
        json={
            "jsonrpc": "2.0",
            "id": 6,
            "method": "message/send",
            "params": {"message": {"parts": [{"kind": "text", "text": "   "}]}},
        },
    )
    assert empty_text.json()["error"]["code"] == -32602
    too_long = await client.post(
        rpc_url,
        json={
            "jsonrpc": "2.0",
            "id": 7,
            "method": "message/send",
            "params": {"message": "x" * 4001},
        },
    )
    assert too_long.json()["error"]["code"] == -32602

    missing_agent = await client.post(
        "/api/a2a/agents/a2a_does_not_exist/rpc",
        json={
            "jsonrpc": "2.0",
            "id": 8,
            "method": "message/send",
            "params": {"message": "hi"},
        },
    )
    assert missing_agent.status_code == 404
    assert missing_agent.json()["error"]["code"] == -32004

    async with session() as db:
        audits_after = int(
            await db.scalar(select(func.count()).select_from(PluginAudit)) or 0
        )
    # public RPC is stateless: no audit / business table writes
    assert audits_after == audits_before

    # disabling the publication immediately blocks the public RPC
    await client.delete(
        f"/api/a2a/publications/{published['id']}", headers=headers
    )
    blocked = await client.post(
        rpc_url,
        json={
            "jsonrpc": "2.0",
            "id": 9,
            "method": "message/send",
            "params": {"message": "hi"},
        },
    )
    assert blocked.status_code == 404


@pytest.mark.anyio
async def test_a2a_publication_tenant_isolation(a2a_api):
    client, ids, session = a2a_api
    headers = {"Authorization": f"Bearer {_jwt(ids['user'])}"}
    published = (
        await client.post(
            "/api/a2a/publications", headers=headers, json={"agent_id": "amy"}
        )
    ).json()["data"]
    async with session() as db:
        other_user = User(
            name=f"a2a-other-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            preferences={},
        )
        db.add(other_user)
        await db.flush()
        tenant = Tenant(
            name=f"personal-a2a-other2-{uuid.uuid4().hex[:6]}", mode="personal"
        )
        db.add(tenant)
        await db.flush()
        other_user.personal_tenant_id = tenant.id
        db.add(
            TenantMember(tenant_id=tenant.id, user_id=other_user.id, role="owner")
        )
        await db.commit()
        other_id = other_user.id
    other_headers = {"Authorization": f"Bearer {_jwt(other_id)}"}
    assert (
        await client.get("/api/a2a/publications", headers=other_headers)
    ).json()["data"]["total"] == 0
    denied = await client.delete(
        f"/api/a2a/publications/{published['id']}", headers=other_headers
    )
    assert denied.status_code == 404


def test_a2a_routes_registered():
    paths = app.openapi()["paths"]
    assert "get" in paths["/api/a2a/publications"]
    assert "post" in paths["/api/a2a/publications"]
    assert "delete" in paths["/api/a2a/publications/{publication_id}"]
    assert "get" in paths["/api/a2a/keys"]
    assert "get" in paths["/api/a2a/agents/{public_id}/agent-card"]
    assert "get" in paths["/api/a2a/agents/{public_id}/.well-known/agent-card.json"]
    assert "post" in paths["/api/a2a/agents/{public_id}/rpc"]
    assert "get" in paths["/.well-known/agent-card/{public_id}.json"]
    assert "get" in paths["/.well-known/a2a-keys.json"]
