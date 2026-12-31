"""E2EE 记忆保险库：服务端盲存设备/包裹/密文同步、隔离校验与临时上下文注入测试。"""

from __future__ import annotations

import base64
import os
import uuid

import httpx
import pytest
from jose import jwt
from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from main import app
from src.chat.dto import ChatRequest
from src.client import get_relation_db
from src.config import algorithm, postgre_addr, secret_key
from src.models import (
    Base,
    E2eeDeviceKey,
    E2eeKeyWrap,
    E2eeMemoryItem,
    Message,
    PersonalLedger,
    PersonalMemoryItem,
    PluginAudit,
    Role,
    Tenant,
    TenantMember,
    User,
)
from src.personal.e2ee import ephemeral_e2ee_context


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _jwk() -> dict:
    return {
        "kty": "EC",
        "crv": "P-256",
        "x": _b64(os.urandom(32)),
        "y": _b64(os.urandom(32)),
        "ext": True,
        "key_ops": ["deriveKey"],
    }


def _jwt(user_id: int) -> str:
    return jwt.encode({"sub": str(user_id), "tv": 0}, secret_key, algorithm=algorithm)


@pytest.fixture
async def e2ee_api():
    schema = f"test_e2ee_vault_{uuid.uuid4().hex[:8]}"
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
            tenant = Tenant(name=f"e2ee-{uuid.uuid4().hex[:6]}", mode="personal")
            other_tenant = Tenant(name=f"e2ee-other-{uuid.uuid4().hex[:6]}", mode="personal")
            db.add_all([tenant, other_tenant])
            await db.flush()
            user = User(
                name=f"e2ee-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=1,
                is_active=True,
                token_version=0,
                personal_tenant_id=tenant.id,
                tenant_id=tenant.id,
                preferences={},
            )
            other = User(
                name=f"e2ee-o-{uuid.uuid4().hex[:6]}",
                password="x",
                role_id=1,
                is_active=True,
                token_version=0,
                personal_tenant_id=other_tenant.id,
                tenant_id=other_tenant.id,
                preferences={},
            )
            db.add_all([user, other])
            await db.flush()
            db.add_all(
                [
                    TenantMember(tenant_id=tenant.id, user_id=user.id, role="owner"),
                    TenantMember(tenant_id=other_tenant.id, user_id=other.id, role="owner"),
                ]
            )
            await db.commit()
            ids = {"user": user.id, "other": other.id, "tenant": tenant.id}
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, ids, session, engine
    finally:
        app.dependency_overrides.pop(get_relation_db, None)
        await engine.dispose()
        async with admin_engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin_engine.dispose()


@pytest.mark.anyio
async def test_e2ee_devices_wraps_and_tenant_isolation(e2ee_api):
    client, ids, session, _engine = e2ee_api
    headers = {"Authorization": f"Bearer {_jwt(ids['user'])}"}
    other_headers = {"Authorization": f"Bearer {_jwt(ids['other'])}"}
    assert (await client.get("/api/personal/e2ee/devices")).status_code == 401
    assert (
        await client.post("/api/personal/e2ee/devices", json={"public_key_jwk": _jwk()})
    ).status_code == 401

    bad_jwk = _jwk()
    bad_jwk["d"] = "secret-private"
    assert (
        await client.post(
            "/api/personal/e2ee/devices",
            headers=headers,
            json={"label": "bad", "public_key_jwk": bad_jwk},
        )
    ).status_code == 422
    assert (
        await client.post(
            "/api/personal/e2ee/devices",
            headers=headers,
            json={"label": "bad", "public_key_jwk": {**_jwk(), "crv": "P-384"}},
        )
    ).status_code == 422

    first = await client.post(
        "/api/personal/e2ee/devices",
        headers=headers,
        json={"label": "MacBook Chrome", "public_key_jwk": _jwk()},
    )
    assert first.status_code == 200, first.text
    dev1 = first.json()["data"]
    assert dev1["status"] == "active" and dev1["wrapped_keys"] == []
    assert dev1["public_key_jwk"]["kty"] == "EC" and "d" not in dev1["public_key_jwk"]
    second = await client.post(
        "/api/personal/e2ee/devices",
        headers=headers,
        json={"label": "iPhone", "public_key_jwk": _jwk()},
    )
    dev2 = second.json()["data"]
    assert dev2["id"] != dev1["id"]

    wrap_value = _b64(os.urandom(48))
    wrap = await client.put(
        f"/api/personal/e2ee/devices/{dev1['id']}/wraps",
        headers=headers,
        json={"key_version": 1, "wrapped_key": wrap_value},
    )
    assert wrap.status_code == 200, wrap.text
    assert wrap.json()["data"]["wrapped_key"] == wrap_value
    wrap2 = await client.put(
        f"/api/personal/e2ee/devices/{dev1['id']}/wraps",
        headers=headers,
        json={"key_version": 2, "wrapped_key": _b64(os.urandom(48))},
    )
    assert wrap2.status_code == 200
    assert (
        await client.put(
            f"/api/personal/e2ee/devices/{dev1['id']}/wraps",
            headers=headers,
            json={"key_version": 1, "wrapped_key": "not-a-wrap!"},
        )
    ).status_code == 422
    assert (
        await client.put(
            f"/api/personal/e2ee/devices/{dev1['id']}/wraps",
            headers=headers,
            json={"key_version": 1, "wrapped_key": wrap_value, "plaintext": "x"},
        )
    ).status_code == 422

    listed = await client.get("/api/personal/e2ee/devices", headers=headers)
    assert listed.status_code == 200
    devices = {item["id"]: item for item in listed.json()["data"]["items"]}
    assert set(devices) == {dev1["id"], dev2["id"]}
    versions = [w["key_version"] for w in devices[dev1["id"]]["wrapped_keys"]]
    assert versions == [2, 1]
    removed = await client.delete(
        f"/api/personal/e2ee/devices/{dev1['id']}/wraps/1", headers=headers
    )
    assert removed.status_code == 200 and removed.json()["data"]["ok"] is True
    assert (
        await client.delete(
            f"/api/personal/e2ee/devices/{dev1['id']}/wraps/2", headers=other_headers
        )
    ).status_code == 404
    after_delete = await client.get("/api/personal/e2ee/devices", headers=headers)
    v_after = [
        w["key_version"]
        for item in after_delete.json()["data"]["items"]
        if item["id"] == dev1["id"]
        for w in item["wrapped_keys"]
    ]
    assert v_after == [2]
    assert (
        await client.put(
            f"/api/personal/e2ee/devices/{dev1['id']}/wraps",
            headers=headers,
            json={"key_version": 1, "wrapped_key": wrap_value},
        )
    ).status_code == 200
    assert (
        await client.get("/api/personal/e2ee/devices", headers=other_headers)
    ).json()["data"]["total"] == 0
    assert (
        await client.put(
            f"/api/personal/e2ee/devices/{dev1['id']}/wraps",
            headers=other_headers,
            json={"key_version": 1, "wrapped_key": wrap_value},
        )
    ).status_code == 404
    assert (
        await client.post(
            f"/api/personal/e2ee/devices/{dev1['id']}/revoke", headers=other_headers
        )
    ).status_code == 404

    revoked = await client.post(
        f"/api/personal/e2ee/devices/{dev1['id']}/revoke", headers=headers
    )
    assert revoked.status_code == 200
    assert revoked.json()["data"]["status"] == "revoked"
    assert revoked.json()["data"]["revoked_at"]
    assert revoked.json()["data"]["wrapped_keys"] == []
    after_revoke = await client.get("/api/personal/e2ee/devices", headers=headers)
    revoked_row = next(
        item for item in after_revoke.json()["data"]["items"] if item["id"] == dev1["id"]
    )
    assert revoked_row["wrapped_keys"] == []
    async with session() as db:
        assert (
            await db.scalar(
                select(func.count())
                .select_from(E2eeKeyWrap)
                .where(E2eeKeyWrap.device_key_id == uuid.UUID(dev1["id"]))
            )
            == 0
        )
    assert (
        await client.put(
            f"/api/personal/e2ee/devices/{dev1['id']}/wraps",
            headers=headers,
            json={"key_version": 3, "wrapped_key": wrap_value},
        )
    ).status_code == 409
    # 撤销幂等
    again = await client.post(
        f"/api/personal/e2ee/devices/{dev1['id']}/revoke", headers=headers
    )
    assert again.status_code == 200 and again.json()["data"]["status"] == "revoked"
    async with session() as db:
        actions = set(
            (
                await db.execute(
                    select(PluginAudit.action).where(
                        PluginAudit.profile == "personal-e2ee"
                    )
                )
            ).scalars().all()
        )
        assert {
            "e2ee_device_register",
            "e2ee_key_wrap_put",
            "e2ee_key_wrap_delete",
            "e2ee_device_revoke",
        } <= actions


@pytest.mark.anyio
async def test_e2ee_memory_ciphertext_sync_tombstone_and_blind_storage(e2ee_api):
    client, ids, session, _engine = e2ee_api
    headers = {"Authorization": f"Bearer {_jwt(ids['user'])}"}
    other_headers = {"Authorization": f"Bearer {_jwt(ids['other'])}"}
    item_id = str(uuid.uuid4())
    nonce = _b64(os.urandom(12))
    ct = _b64(os.urandom(64))
    # 直接提交明文 text 字段必须被拒绝（extra=forbid），避免误把明文发给服务端。
    assert (
        await client.put(
            f"/api/personal/e2ee/memory/items/{item_id}",
            headers=headers,
            json={"key_version": 1, "nonce": nonce, "ciphertext": ct, "text": "secret"},
        )
    ).status_code == 422
    for bad in (
        {"nonce": "short", "ciphertext": ct},
        {"nonce": nonce, "ciphertext": "plain text!"},
        {"nonce": nonce, "ciphertext": ct, "alg": "AES-128-GCM"},
        {"nonce": nonce, "ciphertext": ct, "key_version": 0},
    ):
        assert (
            await client.put(
                f"/api/personal/e2ee/memory/items/{item_id}", headers=headers, json=bad
            )
        ).status_code == 422
    assert (
        await client.put(
            "/api/personal/e2ee/memory/items/bad id!",
            headers=headers,
            json={"key_version": 1, "nonce": nonce, "ciphertext": ct},
        )
    ).status_code == 422

    created = await client.put(
        f"/api/personal/e2ee/memory/items/{item_id}",
        headers=headers,
        json={"key_version": 1, "nonce": nonce, "ciphertext": ct},
    )
    assert created.status_code == 200, created.text
    data = created.json()["data"]
    assert data["item_id"] == item_id and data["seq"] > 0
    assert data["ciphertext"] == ct and data["deleted"] is False
    seq1 = data["seq"]

    first_sync = await client.get("/api/personal/e2ee/memory/sync", headers=headers)
    assert first_sync.status_code == 200
    page = first_sync.json()["data"]
    assert page["full"] is True and page["head_seq"] == seq1
    assert page["cursor"] == f"v1:{seq1}"
    assert len(page["items"]) == 1 and page["items"][0]["ciphertext"] == ct

    # update same item -> new seq; incremental sync only returns updated row.
    ct2 = _b64(os.urandom(80))
    updated = await client.put(
        f"/api/personal/e2ee/memory/items/{item_id}",
        headers=headers,
        json={"key_version": 2, "nonce": nonce, "ciphertext": ct2},
    )
    seq2 = updated.json()["data"]["seq"]
    assert seq2 > seq1
    delta = await client.get(
        f"/api/personal/e2ee/memory/sync?cursor=v1:{seq1}", headers=headers
    )
    d = delta.json()["data"]
    assert [i["item_id"] for i in d["items"]] == [item_id]
    assert d["items"][0]["ciphertext"] == ct2 and d["items"][0]["key_version"] == 2

    # pagination + tombstone.
    item2 = str(uuid.uuid4())
    c2 = (
        await client.put(
            f"/api/personal/e2ee/memory/items/{item2}",
            headers=headers,
            json={"key_version": 2, "nonce": nonce, "ciphertext": _b64(os.urandom(32))},
        )
    ).json()["data"]
    paged = await client.get(
        f"/api/personal/e2ee/memory/sync?cursor=v1:{seq1}&limit=1", headers=headers
    )
    p = paged.json()["data"]
    assert p["has_more"] is True and len(p["items"]) == 1
    assert p["items"][0]["seq"] == seq2
    rest = (
        await client.get(
            f"/api/personal/e2ee/memory/sync?cursor={p['cursor']}", headers=headers
        )
    ).json()["data"]
    assert [i["item_id"] for i in rest["items"]] == [item2]
    assert rest["has_more"] is False

    deleted = await client.delete(
        f"/api/personal/e2ee/memory/items/{item_id}", headers=headers
    )
    assert deleted.status_code == 200
    tomb = deleted.json()["data"]
    assert tomb["deleted"] is True and tomb["ciphertext"] == "" and tomb["nonce"] == ""
    assert tomb["seq"] > c2["seq"]
    assert (
        await client.delete(
            f"/api/personal/e2ee/memory/items/{item_id}", headers=headers
        )
    ).status_code == 200
    assert (
        await client.delete(
            f"/api/personal/e2ee/memory/items/{item_id}", headers=other_headers
        )
    ).status_code == 404

    # tenant isolation: other user sees no items / cannot sync this cursor.
    other_sync = (
        await client.get("/api/personal/e2ee/memory/sync", headers=other_headers)
    ).json()["data"]
    assert other_sync["items"] == [] and other_sync["head_seq"] == 0
    assert (
        await client.get(
            "/api/personal/e2ee/memory/sync?cursor=bogus", headers=headers
        )
    ).status_code == 422
    assert (
        await client.get("/api/personal/e2ee/memory/sync", headers=other_headers)
    ).status_code == 200

    async with session() as db:
        # 服务端表内绝不出现明文；审计 detail 也不含密文/明文。
        row = await db.scalar(select(E2eeMemoryItem).where(E2eeMemoryItem.item_id == item_id))
        assert row is not None and row.deleted is True and row.ciphertext == ""
        audits = (
            await db.execute(
                select(PluginAudit).where(PluginAudit.profile == "personal-e2ee")
            )
        ).scalars().all()
        dumped = str([(a.action, a.target, a.detail) for a in audits])
        assert ct not in dumped and ct2 not in dumped and "secret" not in dumped
        assert await db.scalar(select(func.count()).select_from(E2eeDeviceKey)) == 0
        assert await db.scalar(select(func.count()).select_from(E2eeKeyWrap)) == 0


def test_ephemeral_e2ee_context_and_request_validation():
    block = ephemeral_e2ee_context(
        [{"id": "mem-1", "text": "我对花生过敏"}, {"id": "mem-2", "text": "我喜欢乌龙茶"}]
    )
    assert "<memory_evidence>" in block and "[e2ee:mem-1]" in block
    assert "我对花生过敏" in block and "我喜欢乌龙茶" in block
    assert ephemeral_e2ee_context([]) == ""
    # cap: max 12 items / 6000 chars
    many = [{"id": f"m{i}", "text": "x" * 1000} for i in range(20)]
    block_many = ephemeral_e2ee_context(many)
    assert "m11" not in block_many and "m0" in block_many
    dto = ChatRequest(
        message="我有什么饮食禁忌？",
        surface="amy",
        e2ee_memory=[{"id": "mem-1", "text": "我对花生过敏"}],
    )
    assert dto.e2ee_memory[0].text == "我对花生过敏"
    with pytest.raises(ValidationError):
        ChatRequest(
            message="hi",
            surface="amy",
            e2ee_memory=[{"id": "bad id!", "text": "x"}],
        )
    with pytest.raises(ValidationError):
        ChatRequest(
            message="hi",
            surface="amy",
            e2ee_memory=[{"id": f"m{i}", "text": "x" * 600} for i in range(11)],
        )
    with pytest.raises(ValidationError):
        ChatRequest(
            message="hi",
            surface="amy",
            e2ee_memory=[{"id": "m1", "text": "x", "extra": "no"}],
        )


@pytest.mark.anyio
async def test_e2ee_context_injected_ephemerally_not_persisted(e2ee_api):
    from src.amy.service import prepare_amy_turn
    from src.amy.soul_service import AmySoulService
    from src.chat.history import ChatHistoryService
    from src.personal.service import PersonalService
    from src.user.permissions.service import PermissionService

    _client, ids, session, _engine = e2ee_api
    secret_text = "E2EE_TEMP_SECRET_花生过敏"
    async with session() as db:
        user = await db.get(User, ids["user"])
        await AmySoulService(db).ensure_seed()
        dto = ChatRequest(
            message="我有什么饮食禁忌？",
            surface="amy",
            e2ee_memory=[{"id": "mem-1", "text": secret_text}],
        )
        pc = await prepare_amy_turn(
            user=user,
            dto=dto,
            history_service=ChatHistoryService(db),
            perm_service=PermissionService(db),
            personal_service=PersonalService(db),
        )
        assert "<memory_evidence>" in pc.context_text
        assert secret_text in pc.context_text
        assert secret_text not in pc.user_message.content
        assert secret_text not in str(pc.user_message.meta)
        row = await db.get(Message, pc.user_message.id)
        assert row is not None
        assert secret_text not in (row.content or "")
        assert secret_text not in str(row.meta or {})


@pytest.mark.anyio
async def test_e2ee_migrate_plaintext_memory_scrubs_without_server_backup(e2ee_api):
    from src.personal.projection import MemoryProjection

    client, ids, session, _engine = e2ee_api
    headers = {"Authorization": f"Bearer {_jwt(ids['user'])}"}
    other_headers = {"Authorization": f"Bearer {_jwt(ids['other'])}"}
    secret_text = "E2EE_MIGRATE_SECRET_我对花生过敏"
    async with session() as db:
        item = await MemoryProjection(db).remember(
            ids["tenant"],
            actor="me",
            text=secret_text,
            memory_type="preference",
            evidence=[
                {
                    "source_kind": "message",
                    "source_id": "msg-1",
                    "quote": secret_text,
                }
            ],
        )
        source_id = item.id
        await db.commit()
    async with session() as db:
        ledger_rows = (await db.execute(select(PersonalLedger))).scalars().all()
        ledger_dump = "\n".join(
            (row.text or "") + str(row.payload or {}) for row in ledger_rows
        )
        assert secret_text in ledger_dump

    vault_item_id = f"mig-{source_id}"
    nonce = _b64(os.urandom(12))
    ct = _b64(os.urandom(96))

    async def ensure_vault_item() -> None:
        put = await client.put(
            f"/api/personal/e2ee/memory/items/{vault_item_id}",
            headers=headers,
            json={"key_version": 1, "nonce": nonce, "ciphertext": ct},
        )
        assert put.status_code == 200, put.text

    # confirm 必须为 true；未先写密文条目 409；跨租户 404。
    assert (
        await client.post(
            "/api/personal/e2ee/memory/migrate",
            headers=headers,
            json={
                "source_memory_id": source_id,
                "vault_item_id": vault_item_id,
                "confirm": False,
            },
        )
    ).status_code == 422
    assert (
        await client.post(
            "/api/personal/e2ee/memory/migrate",
            headers=headers,
            json={
                "source_memory_id": source_id,
                "vault_item_id": vault_item_id,
                "confirm": True,
            },
        )
    ).status_code == 409
    await ensure_vault_item()
    assert (
        await client.post(
            "/api/personal/e2ee/memory/migrate",
            headers=other_headers,
            json={
                "source_memory_id": source_id,
                "vault_item_id": vault_item_id,
                "confirm": True,
            },
        )
    ).status_code == 404
    assert (
        await client.post(
            "/api/personal/e2ee/memory/migrate",
            headers=headers,
            json={
                "source_memory_id": "missing-id",
                "vault_item_id": vault_item_id,
                "confirm": True,
            },
        )
    ).status_code == 404

    migrated = await client.post(
        "/api/personal/e2ee/memory/migrate",
        headers=headers,
        json={
            "source_memory_id": source_id,
            "vault_item_id": vault_item_id,
            "confirm": True,
        },
    )
    assert migrated.status_code == 200, migrated.text
    data = migrated.json()["data"]
    assert data["ok"] is True and data["backup_name"] is None
    assert data["vault_item_id"] == vault_item_id

    async with session() as db:
        assert await db.get(PersonalMemoryItem, source_id) is None
        rows = (
            await db.execute(select(PersonalLedger).order_by(PersonalLedger.seq))
        ).scalars().all()
        dumped_ledger = "\n".join(
            [row.text or "" for row in rows] + [str(row.payload or {}) for row in rows]
        )
        assert secret_text not in dumped_ledger
        marker = next(
            row
            for row in rows
            if (row.provenance or {}).get("e2ee_migration")
        )
        assert marker.provenance["e2ee_migration"] == {
            "vault_item_id": vault_item_id
        }
        assert marker.payload["provenance"]["e2ee_migration"] == {
            "vault_item_id": vault_item_id
        }
        vault = await db.scalar(
            select(E2eeMemoryItem).where(E2eeMemoryItem.item_id == vault_item_id)
        )
        assert vault is not None and vault.ciphertext == ct and vault.deleted is False
        audits = (
            await db.execute(
                select(PluginAudit.action).where(
                    PluginAudit.profile == "personal-e2ee"
                )
            )
        ).scalars().all()
        assert "e2ee_memory_migrate" in audits
