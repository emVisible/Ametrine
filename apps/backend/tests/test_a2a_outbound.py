"""公网 A2A 出站 v1：目标卡片指纹 pin、SSRF/allowlist 边界、消息发送与远端任务刷新。"""

from __future__ import annotations

import json
import uuid

import httpx
import pytest
from jose import jwt
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from main import app
from src.a2a import outbound
from src.client import get_relation_db
from src.config import algorithm, postgre_addr, secret_key, settings
from src.models import (
    A2aOutboundRequest,
    A2aOutboundTarget,
    Base,
    PaTask,
    PersonalCompanion,
    PersonalMemoryItem,
    PluginAudit,
    Role,
    Tenant,
    TenantMember,
    User,
)


def _jwt(user_id: int) -> str:
    return jwt.encode({"sub": str(user_id), "tv": 0}, secret_key, algorithm=algorithm)


@pytest.fixture
async def outbound_api():
    schema = f"test_a2a_outbound_{uuid.uuid4().hex[:8]}"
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
            tenant = Tenant(name=f"a2a-out-{uuid.uuid4().hex[:6]}", mode="personal")
            db.add(tenant)
            await db.flush()
            user = User(
                name=f"a2a-out-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=1,
                is_active=True,
                token_version=0,
                personal_tenant_id=tenant.id,
                tenant_id=tenant.id,
                preferences={},
            )
            other_tenant = Tenant(name=f"a2a-out-other-{uuid.uuid4().hex[:6]}", mode="personal")
            other_user = User(
                name=f"a2a-out-o-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=1,
                is_active=True,
                token_version=0,
                personal_tenant_id=other_tenant.id,
                tenant_id=other_tenant.id,
                preferences={},
            )
            db.add_all([other_tenant, user, other_user])
            await db.flush()
            other_user.personal_tenant_id = other_tenant.id
            db.add_all(
                [
                    TenantMember(tenant_id=tenant.id, user_id=user.id, role="owner"),
                    TenantMember(tenant_id=other_tenant.id, user_id=other_user.id, role="owner"),
                    PersonalCompanion(
                        tenant_id=tenant.id, companion_id="amy", name="Amy", tagline="x", color="rose"
                    ),
                ]
            )
            await db.commit()
            ids = {"user": user.id, "other": other_user.id}
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, ids, session
    finally:
        app.dependency_overrides.pop(get_relation_db, None)
        await engine.dispose()
        async with admin_engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin_engine.dispose()


def _card(name="Remote Amy", description="remote card", version="1.0") -> dict:
    return {
        "format": "ametrine.a2a.agent_card.v1",
        "protocol": "a2a",
        "name": name,
        "description": description,
        "version": version,
        "url": "https://remote.test/rpc",
        "skills": [
            {"id": "public-handshake"},
            {"id": "public-request-intake"},
        ],
    }


class _Remote:
    """MockTransport 远端：可切换 card / rpc 行为并记录外发请求。"""

    def __init__(self):
        self.card_body = _card()
        self.card_status = 200
        self.card_raw: bytes | None = None
        self.card_redirect = False
        self.rpc_mode = "message"
        self.rpc_status = 200
        self.rpc_raw: bytes | None = None
        self.rpc_raise: Exception | None = None
        self.rpc_calls: list[dict] = []
        self.card_calls = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/card.json":
            self.card_calls += 1
            if self.card_redirect:
                return httpx.Response(302, headers={"Location": "https://remote.test/other.json"})
            if self.card_status != 200:
                return httpx.Response(self.card_status, content=b"err")
            if self.card_raw is not None:
                return httpx.Response(200, content=self.card_raw)
            return httpx.Response(200, json=self.card_body)
        if request.url.path == "/rpc":
            if self.rpc_raise is not None:
                raise self.rpc_raise
            self.rpc_calls.append(json.loads(request.content.decode("utf-8")))
            if self.rpc_status != 200:
                return httpx.Response(self.rpc_status, content=b"err")
            if self.rpc_raw is not None:
                return httpx.Response(200, content=self.rpc_raw)
            method = self.rpc_calls[-1].get("method")
            if method == "tasks/get":
                if self.rpc_mode == "refresh_completed":
                    result = {"kind": "task", "id": "remote-task-1", "status": {"state": "completed"}}
                else:
                    result = {"kind": "task", "id": "remote-task-1", "status": {"state": "working"}}
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": "1", "result": result})
            if self.rpc_mode == "message":
                result = {
                    "role": "agent",
                    "messageId": "remote-msg-1",
                    "parts": [{"kind": "text", "text": "远端回复：已收到"}],
                }
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": "1", "result": result})
            if self.rpc_mode == "task":
                result = {
                    "kind": "task",
                    "id": "remote-task-1",
                    "status": {"state": "submitted"},
                    "metadata": {"requires_owner_review": True},
                }
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": "1", "result": result})
            if self.rpc_mode == "error":
                return httpx.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": "1",
                        "error": {"code": -32003, "message": "inbox full"},
                    },
                )
            if self.rpc_mode == "garbage":
                return httpx.Response(200, content=b"not-json")
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": "1", "result": {}})
        return httpx.Response(404, content=b"missing")


def _setup_remote(monkeypatch, remote: _Remote, *, private_host: bool = False):
    async def fake_resolve(host: str) -> list[str]:
        if private_host and host == "private.test":
            return ["10.0.0.5"]
        if host == "private.test":
            return ["10.0.0.5"]
        return ["93.184.216.34"]

    monkeypatch.setattr(outbound, "_resolve_host", fake_resolve)
    monkeypatch.setattr(
        outbound,
        "_make_client",
        lambda timeout: httpx.AsyncClient(
            transport=httpx.MockTransport(remote.handler),
            timeout=timeout,
            follow_redirects=False,
        ),
    )
    monkeypatch.setattr(
        settings,
        "a2a_outbound_allowed_hosts",
        "remote.test, private.test, other.test",
    )


async def _public_resolve(host: str) -> list[str]:
    return ["93.184.216.34"]


async def _register(client, headers, remote: _Remote) -> dict:
    preview = await client.post(
        "/api/a2a/outbound/targets/preview",
        headers=headers,
        json={"card_url": "https://remote.test/card.json"},
    )
    assert preview.status_code == 200, preview.text
    digest = preview.json()["data"]["card_sha256"]
    registered = await client.post(
        "/api/a2a/outbound/targets",
        headers=headers,
        json={
            "card_url": "https://remote.test/card.json",
            "expected_card_sha256": digest,
        },
    )
    assert registered.status_code == 200, registered.text
    return registered.json()["data"]


@pytest.mark.anyio
async def test_outbound_target_preview_register_policy_and_pinning(outbound_api, monkeypatch):
    client, ids, session = outbound_api
    headers = {"Authorization": f"Bearer {_jwt(ids['user'])}"}
    other_headers = {"Authorization": f"Bearer {_jwt(ids['other'])}"}
    remote = _Remote()
    _setup_remote(monkeypatch, remote)

    assert (await client.get("/api/a2a/outbound/targets")).status_code == 401
    assert (
        await client.post(
            "/api/a2a/outbound/targets/preview",
            json={"card_url": "https://remote.test/card.json"},
        )
    ).status_code == 401

    # Empty allowlist disables outbound entirely.
    monkeypatch.setattr(settings, "a2a_outbound_allowed_hosts", "")
    disabled = await client.post(
        "/api/a2a/outbound/targets/preview",
        headers=headers,
        json={"card_url": "https://remote.test/card.json"},
    )
    assert disabled.status_code == 403
    monkeypatch.setattr(
        settings, "a2a_outbound_allowed_hosts", "remote.test, private.test, other.test"
    )

    # URL / host / private IP / redirect / size / timeout policy rejections.
    for bad_url in (
        "http://remote.test/card.json",
        "https://evil.test/card.json",
        "https://remote.test:8443/card.json",
        "https://user:pass@remote.test/card.json",
    ):
        resp = await client.post(
            "/api/a2a/outbound/targets/preview", headers=headers, json={"card_url": bad_url}
        )
        assert resp.status_code == 422, (bad_url, resp.text)
    private = await client.post(
        "/api/a2a/outbound/targets/preview",
        headers=headers,
        json={"card_url": "https://private.test/card.json"},
    )
    assert private.status_code == 422
    remote.card_redirect = True
    redirect = await client.post(
        "/api/a2a/outbound/targets/preview",
        headers=headers,
        json={"card_url": "https://remote.test/card.json"},
    )
    assert redirect.status_code == 422
    remote.card_redirect = False
    remote.card_raw = b"{" + b" " * (outbound.MAX_CARD_BYTES + 10) + b"}"
    too_big = await client.post(
        "/api/a2a/outbound/targets/preview",
        headers=headers,
        json={"card_url": "https://remote.test/card.json"},
    )
    assert too_big.status_code == 422
    remote.card_raw = b"not-json"
    garbage = await client.post(
        "/api/a2a/outbound/targets/preview",
        headers=headers,
        json={"card_url": "https://remote.test/card.json"},
    )
    assert garbage.status_code == 502
    remote.card_raw = None
    remote.card_status = 500
    upstream = await client.post(
        "/api/a2a/outbound/targets/preview",
        headers=headers,
        json={"card_url": "https://remote.test/card.json"},
    )
    assert upstream.status_code == 502
    remote.card_status = 200
    # Card must point at an allowlisted HTTPS endpoint too.
    remote.card_body = {**_card(), "url": "https://evil.test/rpc"}
    bad_endpoint = await client.post(
        "/api/a2a/outbound/targets/preview",
        headers=headers,
        json={"card_url": "https://remote.test/card.json"},
    )
    assert bad_endpoint.status_code == 422
    remote.card_body = _card()

    preview = await client.post(
        "/api/a2a/outbound/targets/preview",
        headers=headers,
        json={"card_url": "https://remote.test/card.json"},
    )
    assert preview.status_code == 200, preview.text
    data = preview.json()["data"]
    assert data["name"] == "Remote Amy"
    assert data["endpoint_url"] == "https://remote.test/rpc"
    assert data["public_request_intake"] is True
    assert len(data["card_sha256"]) == 64
    async with session() as db:
        assert await db.scalar(select(func.count()).select_from(A2aOutboundTarget)) == 0

    wrong = await client.post(
        "/api/a2a/outbound/targets",
        headers=headers,
        json={
            "card_url": "https://remote.test/card.json",
            "expected_card_sha256": "0" * 64,
        },
    )
    assert wrong.status_code == 409
    first = await _register(client, headers, remote)
    assert first["status"] == "active" and first["card_sha256"] == data["card_sha256"]
    again = await _register(client, headers, remote)
    assert again["id"] == first["id"]
    listed = await client.get("/api/a2a/outbound/targets", headers=headers)
    assert listed.json()["data"]["total"] == 1
    assert (await client.get("/api/a2a/outbound/targets", headers=other_headers)).json()["data"]["total"] == 0
    assert (
        await client.post(
            f"/api/a2a/outbound/targets/{first['id']}/check", headers=other_headers
        )
    ).status_code == 404
    assert (
        await client.delete(
            f"/api/a2a/outbound/targets/{first['id']}", headers=other_headers
        )
    ).status_code == 404

    # Card mutation flips target to changed and blocks sends until re-confirmed.
    remote.card_body = _card(description="changed card")
    checked = await client.post(
        f"/api/a2a/outbound/targets/{first['id']}/check", headers=headers
    )
    assert checked.status_code == 200, checked.text
    checked_data = checked.json()["data"]
    assert checked_data["changed"] is True and checked_data["status"] == "changed"
    assert checked_data["observed_card_sha256"] != first["card_sha256"]
    blocked = await client.post(
        f"/api/a2a/outbound/targets/{first['id']}/messages",
        headers=headers,
        json={"text": "你好"},
    )
    assert blocked.status_code == 409
    re_registered = await _register(client, headers, remote)
    assert re_registered["id"] == first["id"] and re_registered["status"] == "active"

    deleted = await client.delete(
        f"/api/a2a/outbound/targets/{first['id']}", headers=headers
    )
    assert deleted.status_code == 200
    async with session() as db:
        assert await db.scalar(select(func.count()).select_from(A2aOutboundTarget)) == 0
        actions = set(
            (await db.execute(select(PluginAudit.action).where(PluginAudit.profile == "a2a"))).scalars().all()
        )
    assert {
        "a2a_outbound_target_register",
        "a2a_outbound_target_check",
        "a2a_outbound_target_delete",
    } <= actions


@pytest.mark.anyio
async def test_outbound_send_task_refresh_errors_and_isolation(outbound_api, monkeypatch):
    client, ids, session = outbound_api
    headers = {"Authorization": f"Bearer {_jwt(ids['user'])}"}
    other_headers = {"Authorization": f"Bearer {_jwt(ids['other'])}"}
    remote = _Remote()
    _setup_remote(monkeypatch, remote)
    target = await _register(client, headers, remote)
    target_id = target["id"]

    # One-shot message reply: payload includes intake skill when card advertises it.
    sent = await client.post(
        f"/api/a2a/outbound/targets/{target_id}/messages",
        headers=headers,
        json={"text": "请帮我整理公开议程", "message_id": "msg-one"},
    )
    assert sent.status_code == 200, sent.text
    sent_data = sent.json()["data"]
    assert sent_data["status"] == "completed"
    assert sent_data["response_text"] == "远端回复：已收到"
    assert sent_data["untrusted"] is True
    call = remote.rpc_calls[-1]
    assert call["method"] == "message/send"
    assert call["params"]["metadata"] == {"skill": "public-request-intake"}
    assert call["params"]["message"]["messageId"] == "msg-one"
    assert call["params"]["message"]["parts"][0]["text"] == "请帮我整理公开议程"

    # DNS now resolves to a private address: policy reject, no DB record.
    async def private_resolve(host: str) -> list[str]:
        return ["127.0.0.1"]

    monkeypatch.setattr(outbound, "_resolve_host", private_resolve)
    blocked = await client.post(
        f"/api/a2a/outbound/targets/{target_id}/messages",
        headers=headers,
        json={"text": "私网测试", "message_id": "msg-private"},
    )
    assert blocked.status_code == 422
    async with session() as db:
        assert (
            await db.scalar(
                select(func.count())
                .select_from(A2aOutboundRequest)
                .where(A2aOutboundRequest.client_message_id == "msg-private")
            )
            == 0
        )
    monkeypatch.setattr(outbound, "_resolve_host", lambda host: _public_resolve(host))

    # Idempotent retry does not resend.
    before_calls = len(remote.rpc_calls)
    retry = await client.post(
        f"/api/a2a/outbound/targets/{target_id}/messages",
        headers=headers,
        json={"text": "请帮我整理公开议程", "message_id": "msg-one"},
    )
    assert retry.status_code == 200
    assert retry.json()["data"]["id"] == sent_data["id"]
    assert retry.json()["data"]["idempotent"] is True
    assert len(remote.rpc_calls) == before_calls

    # Remote task response stores remote_task_id and maps state, then refresh.
    remote.rpc_mode = "task"
    as_task = await client.post(
        f"/api/a2a/outbound/targets/{target_id}/messages",
        headers=headers,
        json={"text": "任务型请求", "message_id": "msg-task"},
    )
    assert as_task.status_code == 200
    task_data = as_task.json()["data"]
    assert task_data["status"] == "sent"
    assert task_data["remote_task_id"] == "remote-task-1"
    assert task_data["remote_state"] == "submitted"
    remote.rpc_mode = "refresh_completed"
    refreshed = await client.post(
        f"/api/a2a/outbound/requests/{task_data['id']}/refresh", headers=headers
    )
    assert refreshed.status_code == 200, refreshed.text
    refreshed_data = refreshed.json()["data"]
    assert refreshed_data["status"] == "completed"
    assert refreshed_data["remote_state"] == "completed"
    assert remote.rpc_calls[-1]["method"] == "tasks/get"
    # Refresh on a non-task message is 409.
    assert (
        await client.post(
            f"/api/a2a/outbound/requests/{sent_data['id']}/refresh", headers=headers
        )
    ).status_code == 409

    # Remote RPC error / HTTP error / timeout / oversize / garbage are recorded as failed.
    remote.rpc_mode = "error"
    rpc_err = await client.post(
        f"/api/a2a/outbound/targets/{target_id}/messages",
        headers=headers,
        json={"text": "错误测试", "message_id": "msg-err"},
    )
    assert rpc_err.status_code == 200
    assert rpc_err.json()["data"]["status"] == "failed"
    assert "inbox full" in rpc_err.json()["data"]["error"]
    remote.rpc_mode = "message"
    remote.rpc_status = 500
    http_err = await client.post(
        f"/api/a2a/outbound/targets/{target_id}/messages",
        headers=headers,
        json={"text": "HTTP 错误", "message_id": "msg-http"},
    )
    assert http_err.json()["data"]["status"] == "failed"
    assert "HTTP 500" in http_err.json()["data"]["error"]
    remote.rpc_status = 200
    remote.rpc_raise = httpx.ReadTimeout("timeout")
    timeout = await client.post(
        f"/api/a2a/outbound/targets/{target_id}/messages",
        headers=headers,
        json={"text": "超时", "message_id": "msg-timeout"},
    )
    assert timeout.json()["data"]["status"] == "failed"
    assert "超时" in timeout.json()["data"]["error"]
    remote.rpc_raise = None
    remote.rpc_raw = b"{" + b" " * (outbound.MAX_RPC_BYTES + 10) + b"}"
    oversize = await client.post(
        f"/api/a2a/outbound/targets/{target_id}/messages",
        headers=headers,
        json={"text": "超大", "message_id": "msg-big"},
    )
    assert oversize.json()["data"]["status"] == "failed"
    assert "上限" in oversize.json()["data"]["error"]
    remote.rpc_raw = None
    remote.rpc_mode = "garbage"
    garbage = await client.post(
        f"/api/a2a/outbound/targets/{target_id}/messages",
        headers=headers,
        json={"text": "乱码", "message_id": "msg-bad"},
    )
    assert garbage.json()["data"]["status"] == "failed"
    remote.rpc_mode = "message"

    # Tenant isolation for list/refresh/send + no Amy/PA side effects.
    assert (
        await client.get("/api/a2a/outbound/requests", headers=other_headers)
    ).json()["data"]["total"] == 0
    assert (
        await client.post(
            f"/api/a2a/outbound/requests/{sent_data['id']}/refresh",
            headers=other_headers,
        )
    ).status_code == 404
    assert (
        await client.post(
            f"/api/a2a/outbound/targets/{target_id}/messages",
            headers=other_headers,
            json={"text": "越权"},
        )
    ).status_code == 404
    listed = await client.get(
        f"/api/a2a/outbound/requests?target_id={target_id}", headers=headers
    )
    assert listed.status_code == 200
    assert listed.json()["data"]["total"] >= 7
    async with session() as db:
        from src.models import PaNotification

        assert await db.scalar(select(func.count()).select_from(PaTask)) == 0
        assert await db.scalar(select(func.count()).select_from(PersonalMemoryItem)) == 0
        assert (
            await db.scalar(
                select(func.count()).select_from(PaNotification).where(PaNotification.kind == "a2a_request")
            )
            == 0
        )
        actions = set(
            (await db.execute(select(PluginAudit.action).where(PluginAudit.profile == "a2a"))).scalars().all()
        )
    assert {"a2a_outbound_send", "a2a_outbound_refresh"} <= actions


def test_a2a_outbound_routes_registered():
    paths = app.openapi()["paths"]
    assert "post" in paths["/api/a2a/outbound/targets/preview"]
    assert "get" in paths["/api/a2a/outbound/targets"]
    assert "post" in paths["/api/a2a/outbound/targets"]
    assert "post" in paths["/api/a2a/outbound/targets/{target_id}/check"]
    assert "delete" in paths["/api/a2a/outbound/targets/{target_id}"]
    assert "post" in paths["/api/a2a/outbound/targets/{target_id}/messages"]
    assert "get" in paths["/api/a2a/outbound/requests"]
    assert "post" in paths["/api/a2a/outbound/requests/{request_id}/refresh"]
