"""PAOS Wave 2B：记忆来源信任、污染标记与 fail-closed 准入测试。"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.config import postgre_addr
from src.models import (
    Base,
    PersonalMemoryItem,
    Role,
    Tenant,
    TenantMember,
    User,
)
from src.personal import retrieval
from src.personal.projection import MemoryProjection, item_to_dict
from src.personal.typed import classify_trust, is_admitted_trust


def _with_db(callback):
    schema = f"test_memory_trust_{uuid.uuid4().hex[:8]}"
    base = make_url(postgre_addr)
    admin = create_async_engine(base)
    engine = create_async_engine(
        base,
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def run():
        async with admin.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        try:
            async with engine.begin() as conn:
                await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
                await conn.run_sync(
                    lambda sync_conn: Base.metadata.create_all(
                        sync_conn, checkfirst=False
                    )
                )
            return await callback(factory)
        finally:
            await engine.dispose()
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin.dispose()

    return asyncio.run(run())


async def _seed(factory):
    async with factory() as db:
        if await db.get(Role, 1) is None:
            db.add(Role(id=1, name="user"))
            await db.flush()
        tenant = Tenant(name=f"personal-{uuid.uuid4().hex[:6]}", mode="personal")
        db.add(tenant)
        await db.flush()
        user = User(
            name=f"u-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=1,
            is_active=True,
            token_version=0,
            personal_tenant_id=tenant.id,
        )
        db.add(user)
        await db.flush()
        db.add(TenantMember(tenant_id=tenant.id, user_id=user.id, role="owner"))
        await db.commit()
        await db.refresh(user)
        return tenant, user


def test_trust_classification_rules():
    assert classify_trust("user_stated", []) == ("trusted", False)
    assert classify_trust("user_confirmed", []) == ("trusted", False)
    assert classify_trust("corrected", []) == ("trusted", False)
    assert classify_trust("inferred", [{"source_kind": "message"}]) == ("caution", False)
    assert classify_trust(
        "inferred", [{"source_kind": "web", "source_id": "w1"}]
    ) == ("untrusted", True)
    assert classify_trust("imported", [{"source_kind": "message"}]) == (
        "untrusted",
        True,
    )
    assert is_admitted_trust("trusted", False) is True
    assert is_admitted_trust("caution", False) is True
    assert is_admitted_trust("untrusted", True) is False
    assert is_admitted_trust("trusted", True) is False


def test_write_paths_merge_accept_edit_and_auto_accept_filter():
    async def run(factory):
        tenant, _user = await _seed(factory)
        async with factory() as db:
            projection = MemoryProjection(db)
            message_evidence = [
                {"source_kind": "message", "source_id": "m1", "quote": "我喜欢乌龙茶"}
            ]
            web_evidence = [
                {"source_kind": "web", "source_id": "w1", "quote": "网上说喜欢乌龙茶"}
            ]

            trusted = await projection.remember(
                tenant.id,
                actor="me",
                text="我喜欢乌龙茶",
                memory_type="preference",
                evidence=message_evidence,
            )
            assert trusted.trust_level == "trusted" and trusted.tainted is False

            caution = await projection.create_item(
                tenant.id,
                actor="me",
                memory_type="fact",
                text="我下午通常喝茶",
                evidence=[
                    {"source_kind": "message", "source_id": "m2", "quote": "下午喝茶"}
                ],
                origin="inferred",
                status="active",
                review_status="auto_accepted",
                auto_accept_hours=None,
            )
            assert caution.trust_level == "caution" and caution.tainted is False

            # External/imported evidence on an active item stays untrusted + tainted.
            untrusted = await projection.create_item(
                tenant.id,
                actor="me",
                memory_type="fact",
                text="网上说的外部偏好",
                evidence=web_evidence,
                origin="inferred",
                status="active",
                review_status="auto_accepted",
                auto_accept_hours=72,
            )
            assert untrusted.trust_level == "untrusted" and untrusted.tainted is True

            # Untrusted candidate must never be auto-accepted even if deadline is due.
            untrusted_candidate = await projection.create_item(
                tenant.id,
                actor="me",
                memory_type="fact",
                text="外部候选不能被自动收录",
                evidence=[{"source_kind": "web", "source_id": "w2", "quote": "外部来源"}],
                origin="inferred",
                status="candidate",
                review_status="pending",
                auto_accept_hours=72,
            )
            await db.execute(
                update(PersonalMemoryItem)
                .where(PersonalMemoryItem.id == untrusted_candidate.id)
                .values(auto_accept_at=datetime.now(timezone.utc) - timedelta(seconds=1))
            )
            caution_candidate = await projection.create_item(
                tenant.id,
                actor="me",
                memory_type="fact",
                text="内部推断候选可自动收录",
                evidence=[
                    {"source_kind": "message", "source_id": "m3", "quote": "内部推断"}
                ],
                origin="inferred",
                status="candidate",
                review_status="pending",
                auto_accept_hours=72,
            )
            await db.execute(
                update(PersonalMemoryItem)
                .where(PersonalMemoryItem.id == caution_candidate.id)
                .values(auto_accept_at=datetime.now(timezone.utc) - timedelta(seconds=1))
            )
            await db.commit()
            changed = await projection.auto_accept_due_candidates(tenant.id)
            assert changed == 1
            await db.refresh(untrusted_candidate)
            await db.refresh(caution_candidate)
            assert untrusted_candidate.status == "candidate"
            assert caution_candidate.status == "active"

            # A candidate accepted by the user becomes trusted and untainted.
            accepted = await projection.accept_candidate(
                tenant.id, untrusted_candidate.id, actor="me"
            )
            assert accepted.origin == "user_confirmed"
            assert accepted.trust_level == "trusted" and accepted.tainted is False

            # Merging external duplicate evidence into a trusted item re-taints it until user confirms.
            merged = await projection.create_item(
                tenant.id,
                actor="me",
                memory_type="preference",
                text="我喜欢乌龙茶",
                evidence=web_evidence,
                origin="inferred",
                status="candidate",
                review_status="pending",
                auto_accept_hours=None,
                merge_duplicates=True,
            )
            assert merged.id == trusted.id
            assert merged.trust_level == "untrusted" and merged.tainted is True
            edited = await projection.update_item(
                tenant.id, trusted.id, actor="me", text="我喜欢乌龙茶", op="edit"
            )
            assert edited.trust_level == "trusted" and edited.tainted is False

    _with_db(run)


def test_retrieval_admission_is_fail_closed_and_labels_trust():
    async def run(factory):
        tenant, _user = await _seed(factory)
        async with factory() as db:
            projection = MemoryProjection(db)
            trusted = await projection.remember(
                tenant.id,
                actor="me",
                text="我喜欢喝乌龙茶",
                memory_type="preference",
                evidence=[
                    {"source_kind": "message", "source_id": "m1", "quote": "我喜欢喝乌龙茶"}
                ],
            )
            caution = await projection.create_item(
                tenant.id,
                actor="me",
                memory_type="fact",
                text="我下午习惯喝乌龙茶",
                evidence=[
                    {"source_kind": "message", "source_id": "m2", "quote": "下午喝乌龙茶"}
                ],
                origin="inferred",
                status="active",
                review_status="auto_accepted",
                auto_accept_hours=None,
            )
            untrusted = await projection.create_item(
                tenant.id,
                actor="me",
                memory_type="fact",
                text="网页说我喜欢喝乌龙茶",
                evidence=[
                    {"source_kind": "web", "source_id": "w1", "quote": "乌龙茶外部来源"}
                ],
                origin="inferred",
                status="active",
                review_status="auto_accepted",
                auto_accept_hours=None,
            )
            assert untrusted.tainted is True
            assert item_to_dict(untrusted)["trust_level"] == "untrusted"
            assert item_to_dict(untrusted)["tainted"] is True

            digest = await retrieval.memory_digest(db, tenant.id, max_chars=800)
            digest_ids = {item["id"] for item in digest["items"]}
            assert trusted.id in digest_ids and caution.id in digest_ids
            assert untrusted.id not in digest_ids
            assert "网页说我喜欢喝乌龙茶" not in digest["prompt"]
            by_id = {ref["memory_id"]: ref for ref in digest["references"]}
            assert by_id[trusted.id]["trust_level"] == "trusted"
            assert by_id[caution.id]["trust_level"] == "caution"
            assert all("tainted" in ref for ref in digest["references"])

            pack = await retrieval.recall_v2(db, tenant.id, "乌龙茶", limit=6)
            pack_ids = {item["id"] for item in pack["items"]}
            assert trusted.id in pack_ids and caution.id in pack_ids
            assert untrusted.id not in pack_ids
            assert "网页说我喜欢喝乌龙茶" not in pack["prompt"]
            pack_refs = {ref["memory_id"]: ref for ref in pack["references"]}
            assert pack_refs[trusted.id]["trust_level"] == "trusted"
            assert pack_refs[caution.id]["trust_level"] == "caution"
            public = retrieval.public_items(pack)
            assert all("trust_level" in item and "tainted" in item for item in public)

            # User accepting/confirming the tainted item unlocks injection.
            confirmed = await projection.update_item(
                tenant.id,
                untrusted.id,
                actor="me",
                text="网页说我喜欢喝乌龙茶",
                op="edit",
            )
            assert confirmed.trust_level == "trusted" and confirmed.tainted is False
            pack2 = await retrieval.recall_v2(db, tenant.id, "乌龙茶", limit=6)
            assert confirmed.id in {item["id"] for item in pack2["items"]}

    _with_db(run)


def test_import_quarantines_active_items_and_export_carries_trust():
    async def run(factory):
        tenant1, _user1 = await _seed(factory)
        tenant2, _user2 = await _seed(factory)
        async with factory() as db:
            projection = MemoryProjection(db)
            keep = await projection.remember(
                tenant1.id,
                actor="me",
                text="我喜欢喝乌龙茶",
                memory_type="preference",
                evidence=[
                    {"source_kind": "message", "source_id": "e1", "quote": "我喜欢喝乌龙茶"}
                ],
            )
            caution = await projection.create_item(
                tenant1.id,
                actor="me",
                memory_type="fact",
                text="我下午喝茶",
                evidence=[
                    {"source_kind": "message", "source_id": "e2", "quote": "下午喝茶"}
                ],
                origin="inferred",
                status="active",
                review_status="auto_accepted",
                auto_accept_hours=None,
            )
            exported = await projection.export_data(tenant1.id)
            exported_by_id = {item["id"]: item for item in exported["items"]}
            assert exported_by_id[keep.id]["trust_level"] == "trusted"
            assert exported_by_id[caution.id]["trust_level"] == "caution"
            assert "tainted" in exported_by_id[caution.id]

            imported = await MemoryProjection(db).import_data(
                tenant2.id, exported, dry_run=False
            )
            assert imported["imported"] == 2 and imported["rejected"] == 0
            listed = await MemoryProjection(db).list_items(tenant2.id)
            assert listed["total"] == 2
            assert all(
                item["trust_level"] == "untrusted" and item["tainted"] is True
                for item in listed["items"]
            )
            assert all(item["status"] == "candidate" for item in listed["items"])
            pack = await retrieval.recall_v2(db, tenant2.id, "乌龙茶", limit=4)
            assert pack["items"] == []
            imported_keep = next(
                item for item in listed["items"] if item["text"] == "我喜欢喝乌龙茶"
            )
            accepted = await MemoryProjection(db).accept_candidate(
                tenant2.id, imported_keep["id"], actor="me"
            )
            assert accepted.trust_level == "trusted" and accepted.tainted is False
            pack_after = await retrieval.recall_v2(db, tenant2.id, "乌龙茶", limit=4)
            assert any(item["id"] == imported_keep["id"] for item in pack_after["items"])

    _with_db(run)
