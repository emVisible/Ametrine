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
from src.a2a.signing import (
    canonical_card_bytes,
    verify_agent_card,
    verify_jws_signatures,
)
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


class _FakeSupervisor:
    def __init__(self):
        self.started: list[dict] = []

    async def start_turn(
        self, user, session_id, prompt, attachments=None, *, mode="queue", **kwargs
    ):
        self.started.append(
            {"session_id": session_id, "prompt": prompt, "mode": mode}
        )
        return {"run_id": str(uuid.uuid4()), "session_id": session_id}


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

    from src.build.dsh import get_supervisor

    supervisor = _FakeSupervisor()
    app.dependency_overrides[get_relation_db] = override_db
    app.dependency_overrides[get_supervisor] = lambda: supervisor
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
                tenant_id=tenant.id,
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
            yield client, ids, session, supervisor
    finally:
        app.dependency_overrides.pop(get_relation_db, None)
        app.dependency_overrides.pop(get_supervisor, None)
        await engine.dispose()
        async with admin_engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin_engine.dispose()


@pytest.mark.anyio
async def test_a2a_publication_opt_in_signed_card_keys_and_well_known(a2a_api):
    client, ids, session, _sup = a2a_api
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
        "publicRequestIntake": False,
    }
    assert card["skills"][0]["id"] == "public-handshake"
    assert card["url"] == f"/api/a2a/agents/{public_id}/rpc"
    signature = card["signature"]
    assert signature["algorithm"] == "Ed25519"
    assert signature["kid"] == pub["key_id"]
    assert verify_agent_card(card) is True
    assert card["supportedInterfaces"] == [
        {
            "url": f"/api/a2a/agents/{public_id}/rpc",
            "protocolBinding": "JSONRPC",
            "protocolVersion": "1.0",
        }
    ]
    assert len(card["signatures"]) == 1
    jws_entry = card["signatures"][0]
    protected = json.loads(_decode_b64url(jws_entry["protected"]).decode("utf-8"))
    assert protected == {"alg": "EdDSA", "kid": pub["key_id"], "typ": "JOSE"}
    assert verify_jws_signatures(card) is True
    tampered_card = {**card, "name": "Evil"}
    assert verify_jws_signatures(tampered_card) is False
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
    body = {
        key: value
        for key, value in card.items()
        if key not in ("signature", "signatures")
    }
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
    client, ids, session, _sup = a2a_api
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
        "public_request_intake": False,
        "supported_methods": ["message/send"],
        "skills": ["public-handshake"],
    }
    assert ids["name"] not in json.dumps(result, ensure_ascii=False)

    # A2A v1.0 method alias SendMessage: unified Part shape and ROLE_AGENT / TASK_STATE_* enums
    v1 = await client.post(
        rpc_url,
        json={
            "jsonrpc": "2.0",
            "id": "v1-1",
            "method": "SendMessage",
            "params": {
                "message": {
                    "role": "ROLE_USER",
                    "messageId": "v1-client-1",
                    "parts": [{"text": "你好，你能做什么？", "mediaType": "text/plain"}],
                }
            },
        },
    )
    assert v1.status_code == 200, v1.text
    v1_result = v1.json()["result"]
    assert v1_result["role"] == "ROLE_AGENT"
    assert "kind" not in v1_result
    assert v1_result["parts"][0]["mediaType"] == "text/plain"
    assert "公网 A2A 握手" in v1_result["parts"][0]["text"]
    assert v1_result["metadata"]["mode"] == "public_handshake"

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
    client, ids, session, _sup = a2a_api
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


@pytest.mark.anyio
async def test_a2a_request_intake_owner_review_idempotency_and_quota(a2a_api, monkeypatch):
    import src.a2a.service as a2a_service

    client, ids, session, sup = a2a_api
    headers = {"Authorization": f"Bearer {_jwt(ids['user'])}"}
    pub = (
        await client.post(
            "/api/a2a/publications", headers=headers, json={"agent_id": "amy"}
        )
    ).json()["data"]
    publication_id = pub["id"]
    public_id = pub["public_id"]
    rpc_url = f"/api/a2a/agents/{public_id}/rpc"

    # Default: request intake disabled; handshake only.
    card_off = (await client.get(f"/api/a2a/agents/{public_id}/agent-card")).json()
    assert card_off["capabilities"]["publicRequestIntake"] is False
    assert [skill["id"] for skill in card_off["skills"]] == ["public-handshake"]
    disabled_request = await client.post(
        rpc_url,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "message/send",
            "params": {
                "metadata": {"skill": "public-request-intake"},
                "message": "请帮我整理公开议程",
            },
        },
    )
    assert disabled_request.json()["error"]["code"] == -32003
    assert (
        await client.post(
            rpc_url,
            json={"jsonrpc": "2.0", "id": 2, "method": "tasks/get", "params": {"id": "x"}},
        )
    ).json()["error"]["code"] == -32601

    # Owner enables request intake; signed card changes and advertises request skill/tasks/get.
    enabled = await client.patch(
        f"/api/a2a/publications/{publication_id}",
        headers=headers,
        json={"allow_requests": True},
    )
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["data"]["allow_requests"] is True
    card_on = (await client.get(f"/api/a2a/agents/{public_id}/agent-card")).json()
    assert card_on["capabilities"]["publicRequestIntake"] is True
    assert [skill["id"] for skill in card_on["skills"]] == [
        "public-handshake",
        "public-request-intake",
    ]
    assert card_on["security"]["supported_methods"] == ["message/send", "tasks/get"]
    assert card_on["security"]["public_request_intake"] is True
    assert card_on["signature"]["value"] != card_off["signature"]["value"]
    assert verify_agent_card(card_on) is True
    assert (
        await client.patch(
            f"/api/a2a/publications/{publication_id}", json={"allow_requests": True}
        )
    ).status_code == 401

    request_payload = {
        "jsonrpc": "2.0",
        "id": "r1",
        "method": "message/send",
        "params": {
            "metadata": {"skill": "public-request-intake"},
            "message": {
                "role": "user",
                "messageId": "client-msg-1",
                "metadata": {"sender_label": "Remote Agent"},
                "parts": [{"kind": "text", "text": "请帮我整理公开活动议程，不访问私人数据。"}],
            },
        },
    }
    first = await client.post(rpc_url, json=request_payload)
    assert first.status_code == 200, first.text
    task = first.json()["result"]
    assert task["kind"] == "task"
    assert task["contextId"] == public_id
    assert task["status"]["state"] == "submitted"
    assert task["metadata"] == {
        "public_id": public_id,
        "public_request_intake": True,
        "requires_owner_review": True,
        "handed_off_to_pa_task": False,
    }
    assert "私人数据" not in json.dumps(task, ensure_ascii=False)
    first_id = task["id"]

    # Same client messageId is idempotent: returns same task, no duplicate row.
    duplicate = await client.post(rpc_url, json=request_payload)
    assert duplicate.json()["result"]["id"] == first_id

    second_payload = {
        **request_payload,
        "id": "r2",
        "params": {
            **request_payload["params"],
            "message": {
                "role": "user",
                "messageId": "client-msg-2",
                "metadata": {"sender_label": "Other Agent"},
                "parts": [{"kind": "text", "text": "请提供公开的活动时间表。"}],
            },
        },
    }
    second = await client.post(rpc_url, json=second_payload)
    second_id = second.json()["result"]["id"]
    assert second_id != first_id

    # Notification does not create a request.
    notification = await client.post(
        rpc_url,
        json={
            "jsonrpc": "2.0",
            "method": "message/send",
            "params": {
                "metadata": {"skill": "public-request-intake"},
                "message": "no id notification",
            },
        },
    )
    assert notification.status_code == 202
    invalid_skill = await client.post(
        rpc_url,
        json={
            "jsonrpc": "2.0",
            "id": 5,
            "method": "message/send",
            "params": {"metadata": {"skill": "public-request-intake"}, "message": "   "},
        },
    )
    assert invalid_skill.json()["error"]["code"] == -32602

    # tasks/get returns bounded Task state only (no text / sender / decision note).
    got = await client.post(
        rpc_url,
        json={"jsonrpc": "2.0", "id": 3, "method": "tasks/get", "params": {"id": first_id}},
    )
    assert got.status_code == 200
    assert got.json()["result"]["status"]["state"] == "submitted"
    assert "text" not in got.json()["result"]
    assert "公开活动议程" not in json.dumps(got.json()["result"], ensure_ascii=False)
    got_v1 = await client.post(
        rpc_url,
        json={"jsonrpc": "2.0", "id": "v1-get", "method": "GetTask", "params": {"id": first_id}},
    )
    assert got_v1.status_code == 200
    v1_task = got_v1.json()["result"]
    assert v1_task["status"]["state"] == "TASK_STATE_SUBMITTED"
    assert "kind" not in v1_task
    assert v1_task["metadata"]["requires_owner_review"] is True
    missing_task = await client.post(
        rpc_url,
        json={
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tasks/get",
            "params": {"id": str(uuid.uuid4())},
        },
    )
    assert missing_task.json()["error"]["code"] == -32004

    async with session() as db:
        from src.models import A2aInboundRequest

        pending_rows = (
            await db.execute(
                select(A2aInboundRequest).where(
                    A2aInboundRequest.publication_id == uuid.UUID(publication_id)
                )
            )
        ).scalars().all()
    assert len(pending_rows) == 2

    async with session() as db:
        from src.mobile.push import build_push_payload
        from src.models import PaNotification

        notifications = (
            await db.execute(
                select(PaNotification).where(PaNotification.kind == "a2a_request")
            )
        ).scalars().all()
        assert len(notifications) == 2
        assert {row.status for row in notifications} == {"pending"}
        assert {row.user_id for row in notifications} == {ids["user"]}
        for row in notifications:
            assert row.dedupe_key == f"a2a-request:{row.payload['request_id']}"
            assert set(row.payload) == {"request_id", "public_id"}
            assert row.body == ""
            dumped = json.dumps(
                {"title": row.title, "body": row.body, "payload": row.payload},
                ensure_ascii=False,
            )
            assert "公开活动" not in dumped and "Remote Agent" not in dumped
            push = build_push_payload(row)
            assert push["kind"] == "a2a_request" and push["url"] == "/m"
            assert "公开活动" not in json.dumps(push, ensure_ascii=False)

    # Quota: pending cap protects the owner inbox from unauthenticated flooding.
    monkeypatch.setattr(a2a_service, "A2A_MAX_PENDING_REQUESTS", 2)
    full = await client.post(
        rpc_url,
        json={
            **request_payload,
            "id": "r3",
            "params": {
                **request_payload["params"],
                "message": {
                    "role": "user",
                    "messageId": "client-msg-3",
                    "parts": [{"kind": "text", "text": "第三条请求"}],
                },
            },
        },
    )
    assert full.json()["error"]["code"] == -32003
    monkeypatch.setattr(a2a_service, "A2A_MAX_PENDING_REQUESTS", 50)

    # Owner inbox list (JWT) shows bounded request details; other tenant sees nothing.
    listed = await client.get(
        f"/api/a2a/requests?status=pending&public_id={public_id}", headers=headers
    )
    assert listed.status_code == 200, listed.text
    listed_data = listed.json()["data"]
    assert listed_data["counts"] == {
        "pending": 2,
        "accepted": 0,
        "rejected": 0,
        "dispatched": 0,
        "total": 2,
    }
    assert [item["text"] for item in listed_data["items"]] == [
        "请提供公开的活动时间表。",
        "请帮我整理公开活动议程，不访问私人数据。",
    ]
    assert listed_data["items"][1]["sender_label"] == "Remote Agent"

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
        other_tenant = Tenant(
            name=f"personal-a2a-other-{uuid.uuid4().hex[:6]}", mode="personal"
        )
        db.add(other_tenant)
        await db.flush()
        other_user.personal_tenant_id = other_tenant.id
        db.add(
            TenantMember(tenant_id=other_tenant.id, user_id=other_user.id, role="owner")
        )
        await db.commit()
        other_id = other_user.id
    other_headers = {"Authorization": f"Bearer {_jwt(other_id)}"}
    assert (
        await client.get("/api/a2a/requests", headers=other_headers)
    ).json()["data"]["total"] == 0
    assert (
        await client.post(
            f"/api/a2a/requests/{first_id}/accept",
            headers=other_headers,
            json={"note": "越权"},
        )
    ).status_code == 404
    assert (
        await client.post(
            f"/api/a2a/requests/{first_id}/dispatch",
            headers=other_headers,
            json={},
        )
    ).status_code == 404
    assert (
        await client.post(
            f"/api/a2a/requests/{first_id}/start", headers=other_headers
        )
    ).status_code == 404
    assert (
        await client.post(f"/api/a2a/requests/{first_id}/start")
    ).status_code == 401

    # Owner accepts first / rejects second; repeat decision is 409.
    accepted = await client.post(
        f"/api/a2a/requests/{first_id}/accept",
        headers=headers,
        json={"note": "已收悉，仅人工处理"},
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["data"]["status"] == "accepted"
    assert accepted.json()["data"]["decision_note"] == "已收悉，仅人工处理"
    rejected = await client.post(
        f"/api/a2a/requests/{second_id}/reject", headers=headers, json={}
    )
    assert rejected.status_code == 200
    assert rejected.json()["data"]["status"] == "rejected"
    async with session() as db:
        from src.models import PaNotification

        notif_rows = (
            await db.execute(
                select(PaNotification).where(PaNotification.kind == "a2a_request")
            )
        ).scalars().all()
        assert {row.status for row in notif_rows} == {"withdrawn"}
    assert (
        await client.post(f"/api/a2a/requests/{first_id}/accept", headers=headers, json={})
    ).status_code == 409
    assert (
        await client.post(
            f"/api/a2a/requests/{first_id}/accept",
            headers=headers,
            json={"note": "x" * 1001},
        )
    ).status_code == 422

    # public tasks/get reflects terminal state but never exposes owner note or body.
    got_done = await client.post(
        rpc_url,
        json={"jsonrpc": "2.0", "id": 6, "method": "tasks/get", "params": {"id": first_id}},
    )
    result_done = got_done.json()["result"]
    assert result_done["status"]["state"] == "completed"
    assert result_done["metadata"]["requires_owner_review"] is False
    dumped = json.dumps(result_done, ensure_ascii=False)
    assert "已收悉" not in dumped and "公开活动议程" not in dumped
    got_rejected = await client.post(
        rpc_url,
        json={
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tasks/get",
            "params": {"id": second_id},
        },
    )
    assert got_rejected.json()["result"]["status"]["state"] == "rejected"

    accepted_list = await client.get(
        "/api/a2a/requests?status=accepted", headers=headers
    )
    assert accepted_list.json()["data"]["counts"]["accepted"] == 1
    assert accepted_list.json()["data"]["counts"]["rejected"] == 1
    assert [item["id"] for item in accepted_list.json()["data"]["items"]] == [first_id]

    # Owner hands accepted request off to a queued PA task (start=False, explicit action only).
    dispatched = await client.post(
        f"/api/a2a/requests/{first_id}/dispatch", headers=headers, json={}
    )
    assert dispatched.status_code == 200, dispatched.text
    dispatched_data = dispatched.json()["data"]
    assert dispatched_data["status"] == "dispatched"
    task_id = dispatched_data["pa_task_id"]
    assert task_id and dispatched_data["dispatched_at"]
    assert dispatched_data["pa_task_stage"] == "queued"
    async with session() as db:
        from src.models import PaTask

        task_row = await db.get(PaTask, uuid.UUID(task_id))
        assert task_row is not None
        assert task_row.stage == "queued"
        assert task_row.origin["source"] == "a2a_public_request"
        assert task_row.origin["request_id"] == first_id
        assert "未认证外部代理" in task_row.goal
        assert "请帮我整理公开活动议程" in task_row.goal
    assert (
        await client.post(
            f"/api/a2a/requests/{first_id}/dispatch", headers=headers, json={}
        )
    ).status_code == 409
    assert (
        await client.post(
            f"/api/a2a/requests/{second_id}/dispatch", headers=headers, json={}
        )
    ).status_code == 409
    post_dispatch_list = await client.get("/api/a2a/requests", headers=headers)
    assert post_dispatch_list.json()["data"]["counts"] == {
        "pending": 0,
        "accepted": 0,
        "rejected": 1,
        "dispatched": 1,
        "total": 2,
    }
    dispatched_list = await client.get(
        "/api/a2a/requests?status=dispatched", headers=headers
    )
    assert dispatched_list.json()["data"]["items"][0]["pa_task_stage"] == "queued"

    # Queued-but-not-started task is still submitted from the public view.
    got_submitted = await client.post(
        rpc_url,
        json={"jsonrpc": "2.0", "id": 8, "method": "tasks/get", "params": {"id": first_id}},
    )
    submitted_result = got_submitted.json()["result"]
    assert submitted_result["status"]["state"] == "submitted"
    assert submitted_result["metadata"]["handed_off_to_pa_task"] is True
    assert task_id not in json.dumps(submitted_result, ensure_ascii=False)

    # Owner explicitly starts the queued PA task; public status becomes working.
    assert (
        await client.post(
            f"/api/a2a/requests/{second_id}/start", headers=headers
        )
    ).status_code == 409
    assert len(sup.started) == 0
    started = await client.post(
        f"/api/a2a/requests/{first_id}/start", headers=headers
    )
    assert started.status_code == 200, started.text
    started_data = started.json()["data"]
    assert started_data["status"] == "dispatched"
    assert started_data["pa_task_stage"] == "working"
    assert len(sup.started) == 1
    assert sup.started[0]["mode"] == "queue"
    assert "未认证外部代理" in sup.started[0]["prompt"]
    assert (
        await client.post(
            f"/api/a2a/requests/{first_id}/start", headers=headers
        )
    ).status_code == 409
    async with session() as db:
        from src.models import PaTaskInput

        task_row = await db.get(PaTask, uuid.UUID(task_id))
        await db.refresh(task_row)
        assert task_row.stage == "working"
        inputs = (
            await db.execute(
                select(PaTaskInput).where(PaTaskInput.task_id == task_row.id)
            )
        ).scalars().all()
        assert inputs and inputs[0].status == "delivered"

    got_working = await client.post(
        rpc_url,
        json={"jsonrpc": "2.0", "id": 9, "method": "tasks/get", "params": {"id": first_id}},
    )
    working_result = got_working.json()["result"]
    assert working_result["status"]["state"] == "working"
    assert working_result["metadata"]["handed_off_to_pa_task"] is True
    assert task_id not in json.dumps(working_result, ensure_ascii=False)
    async with session() as db:
        task_row = await db.get(PaTask, uuid.UUID(task_id))
        task_row.stage = "done"
        await db.commit()
    got_completed = await client.post(
        rpc_url,
        json={"jsonrpc": "2.0", "id": 10, "method": "tasks/get", "params": {"id": first_id}},
    )
    assert got_completed.json()["result"]["status"]["state"] == "completed"

    # Disabling the publication blocks public RPC but owner can still review history.
    await client.delete(f"/api/a2a/publications/{publication_id}", headers=headers)
    assert (await client.post(rpc_url, json=request_payload)).status_code == 404
    still_listed = await client.get("/api/a2a/requests", headers=headers)
    assert still_listed.json()["data"]["counts"]["total"] == 2

    async with session() as db:
        actions = set(
            (
                await db.execute(
                    select(PluginAudit.action).where(PluginAudit.profile == "a2a")
                )
            ).scalars().all()
        )
    assert {
        "a2a_request_intake_enable",
        "a2a_request_accept",
        "a2a_request_reject",
        "a2a_request_dispatch",
        "a2a_request_start",
    } <= actions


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
    assert "patch" in paths["/api/a2a/publications/{publication_id}"]
    assert "get" in paths["/api/a2a/requests"]
    assert "post" in paths["/api/a2a/requests/{request_id}/accept"]
    assert "post" in paths["/api/a2a/requests/{request_id}/reject"]
    assert "post" in paths["/api/a2a/requests/{request_id}/dispatch"]
    assert "post" in paths["/api/a2a/requests/{request_id}/start"]
