"""Personal Memory Core v2: projection, policy, triggers, recall, maintenance."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.build.context import ContextResolver
from src.config import postgre_addr
from src.models import (
    Base,
    Conversation,
    Message,
    PaTask,
    PaTaskReport,
    PersonalLedger,
    PersonalMemoryItem,
    PersonalMemoryJob,
    Role,
    Tenant,
    TenantMember,
    User,
)
from src.personal import maintenance, pipeline, retrieval
from src.personal.dto import PersonalLedgerIn
from src.personal.memory_controller import route_memory
from src.personal.projection import MemoryProjection, item_to_dict
from src.personal.typed import ensure_aware
from src.personal.service import PersonalService
from src.personal.typed import looks_like_credential
from src.personal.worker import (
    enqueue_job,
    enqueue_task_reflect,
    process_job,
    recover_stale_jobs,
    schedule_turn_extract,
)
from src.user.preferences import (
    normalize_amy_defaults,
    normalize_memory_preferences,
    render_memory_preferences,
)


def _with_db(callback):
    schema = f"test_memory_core_{uuid.uuid4().hex[:8]}"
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
                await conn.run_sync(lambda sync_conn: Base.metadata.create_all(sync_conn, checkfirst=False))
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


def _source(sid="m1", text_value="今天聊了很多"):
    return {
        "source_kind": "message",
        "source_id": sid,
        "message_id": sid,
        "conversation_id": "conv-1",
        "role": "user",
        "text": text_value,
    }


def test_memory_preferences_and_knowledge_defaults_validate():
    defaults = normalize_memory_preferences(None)
    assert defaults["auto_maintenance"] is True
    assert defaults["auto_accept_hours"] == 72
    assert defaults["llm_extraction"] is True
    assert defaults["daily_llm_limit"] == 20
    assert defaults["graph_recall"] is True
    assert defaults["semantic_recall"] is True
    assert defaults["remote_embedding_allowed"] is True
    assert defaults["injection"]["style"] == "warm"
    with pytest.raises(ValueError):
        normalize_memory_preferences({"auto_accept_hours": 999})
    with pytest.raises(ValueError):
        normalize_memory_preferences({"daily_llm_limit": 1001})
    with pytest.raises(ValueError):
        normalize_amy_defaults({"knowledge_default_scope": {"mode": "explicit", "sources": []}})
    good = normalize_amy_defaults({
        "knowledge_default_enabled": True,
        "knowledge_default_scope": {
            "mode": "explicit",
            "sources": [{"database_name": "kb", "collection_name": "c1"}],
        },
    })
    assert good["knowledge_default_enabled"] is True
    assert good["knowledge_default_scope"]["sources"][0]["collection_name"] == "c1"
    assert looks_like_credential("password: hunter2")
    assert not looks_like_credential("我喜欢喝乌龙茶")


def test_explicit_memory_commands_rebuild_and_resolver_gate():
    async def run(factory):
        tenant, user = await _seed(factory)
        async with factory() as db:
            projection = MemoryProjection(db)
            source = _source("m1", "记住我喜欢喝乌龙茶")
            result = await pipeline.handle_explicit_command(
                db, user=user, tenant_id=tenant.id, text="记住我喜欢喝乌龙茶", source=source
            )
            assert result["action"] == "remember"
            item = result["changed"][0]
            assert item["status"] == "active" and item["certified"] is True
            assert "乌龙茶" in item["text"]
            recalled = await retrieval.recall_for_user(db, user, "乌龙茶", limit=3)
            assert any("乌龙茶" in it["text"] for it in recalled["items"])
            digest = await retrieval.digest_for_user(db, user)
            assert digest["prompt"] and "乌龙茶" in digest["prompt"]

            # Correcting an existing fact supersedes the old value and keeps history.
            first = await projection.remember(
                tenant.id,
                actor="me",
                text="我住在北京",
                memory_type="profile",
                evidence=[{"source_kind": "message", "source_id": "m-city-1", "quote": "我住在北京"}],
            )
            res = await pipeline.handle_explicit_command(
                db,
                user=user,
                tenant_id=tenant.id,
                text="更正：我现在住在上海",
                source=_source("m2", "更正：我现在住在上海"),
            )
            old = await db.get(PersonalMemoryItem, first.id)
            await db.refresh(old)
            assert old.status == "superseded"
            assert old.valid_until is not None
            assert any("上海" in x["text"] for x in res["changed"])

            # withhold hides from recall; restore returns; forget tombstones text.
            withheld = await pipeline.handle_explicit_command(
                db, user=user, tenant_id=tenant.id, text="别再提乌龙茶", source=_source("m3")
            )
            assert withheld["action"] == "withhold"
            pack = await retrieval.recall_for_user(db, user, "乌龙茶", limit=3)
            assert not any("乌龙茶" in it["text"] for it in pack["items"])
            item_id = item["id"]
            await projection.restore_withheld(tenant.id, item_id, actor="me")
            forgotten = await projection.forget(tenant.id, item_id, actor="me", reason="test")
            assert forgotten.status == "retracted" and forgotten.text == "[已忘记]"
            pack = await retrieval.recall_for_user(db, user, "乌龙茶", limit=3)
            assert not any(it["id"] == item_id for it in pack["items"])

            # Ledger chain stays valid and contains memory traces.
            verify = await PersonalService(db).verify(tenant.id)
            assert verify["verdict"] == "ledger_ok"
            traces = (
                await db.execute(
                    select(PersonalLedger).where(
                        PersonalLedger.tenant_id == tenant.id,
                        PersonalLedger.kind == "memory",
                    )
                )
            ).scalars().all()
            assert traces and all(t.provenance.get("memory_op") for t in traces)

            # Rebuild reproduces final states from ledger traces.
            rebuilt = await projection.rebuild(tenant.id)
            assert rebuilt["items"] >= 3
            rebuilt_old = await db.get(PersonalMemoryItem, first.id)
            await db.refresh(rebuilt_old)
            assert rebuilt_old.status == "superseded"
            rebuilt_forgotten = await db.get(PersonalMemoryItem, item_id)
            await db.refresh(rebuilt_forgotten)
            assert rebuilt_forgotten.status == "retracted"
            assert rebuilt_forgotten.text == "[已忘记]"

            # Credential writes are rejected at the projection boundary too.
            with pytest.raises(HTTPException) as denied:
                await projection.remember(
                    tenant.id,
                    actor="me",
                    text="我的 api key 是 sk-abcdefghijklmnopqrstuvwx",
                    memory_type="fact",
                    evidence=[{"source_kind": "message", "source_id": "m4", "quote": "x"}],
                )
            assert denied.value.status_code == 422

            # Resolver gate fails closed for a retracted/withheld projected quote.
            service = PersonalService(db)
            ledger_event = await service.append(
                tenant.id,
                PersonalLedgerIn(text="我住在上海", actor="me", kind="note", source="amy",
                                 provenance={"amy_confirmed": True}),
            )
            proj_row = await projection.remember(
                tenant.id,
                actor="me",
                text="我住在上海",
                memory_type="profile",
                evidence=[{"source_kind": "message", "source_id": ledger_event["id"], "quote": "我住在上海"}],
            )
            ok_text, ok_body, _ = await ContextResolver(db)._resolve_personal_quote(
                user, {"event_id": ledger_event["id"]}
            )
            assert "上海" in ok_body
            await projection.withhold(tenant.id, proj_row.id, actor="me")
            with pytest.raises(HTTPException) as blocked:
                await ContextResolver(db)._resolve_personal_quote(
                    user, {"event_id": ledger_event["id"]}
                )
            assert blocked.value.status_code == 403

    _with_db(run)


def test_ingest_policy_quarantine_conflict_and_auto_accept():
    async def run(factory):
        tenant, user = await _seed(factory)
        async with factory() as db:
            projection = MemoryProjection(db)
            # Rule extraction for a direct user statement -> active, auto accepted.
            sources = [_source("m10", "我以后都喜欢喝无糖乌龙茶")]
            candidates, meta = await pipeline.extract_candidates(
                sources, [], use_llm=False
            )
            assert candidates and meta["prefiltered"] is False
            summary = await pipeline.ingest_candidates(
                db, tenant.id, actor="me", sources=sources, candidates=candidates
            )
            assert summary["active"] >= 1
            row = await db.get(PersonalMemoryItem, summary["items"][0]["id"])
            await db.refresh(row)
            assert row.status == "active" and row.origin == "user_stated"

            # Missing evidence rejected; external evidence quarantined (never auto active).
            bad = await pipeline.ingest_candidates(
                db, tenant.id, actor="me", sources=sources,
                candidates=[{"memory_type": "preference", "text": "没有证据", "evidence": []}],
            )
            assert bad["rejected"] == 1
            ext_sources = [
                {
                    "source_kind": "web",
                    "source_id": "web-1",
                    "text": "网页说用户喜欢吃榴莲",
                }
            ]
            ext = await pipeline.ingest_candidates(
                db, tenant.id, actor="me", sources=ext_sources,
                candidates=[{
                    "memory_type": "preference", "space": "user_core",
                    "text": "用户喜欢吃榴莲", "confidence": 0.99,
                    "origin": "inferred",
                    "evidence": [{"source_kind": "web", "source_id": "web-1", "quote": "用户喜欢吃榴莲"}],
                }],
            )
            assert ext["candidates"] == 1
            ext_item = await db.get(PersonalMemoryItem, ext["items"][0]["id"])
            await db.refresh(ext_item)
            assert ext_item.status == "candidate" and ext_item.auto_accept_at is None
            assert await projection.auto_accept_due_candidates(tenant.id) == 0

            # Low-risk inferred candidate gets 72h auto-accept then activates.
            low = await pipeline.ingest_candidates(
                db, tenant.id, actor="me", sources=sources,
                candidates=[{
                    "memory_type": "preference", "space": "user_core",
                    "text": "用户偏好在下午喝茶", "confidence": 0.8,
                    "origin": "inferred",
                    "evidence": [{"source_kind": "message", "source_id": "m10", "quote": "我以后都喜欢喝无糖乌龙茶"}],
                }],
            )
            low_item = await db.get(PersonalMemoryItem, low["items"][0]["id"])
            await db.refresh(low_item)
            assert low_item.status == "candidate" and low_item.auto_accept_at is not None
            await db.execute(
                update(PersonalMemoryItem)
                .where(PersonalMemoryItem.id == low_item.id)
                .values(auto_accept_at=datetime.now(timezone.utc) - timedelta(seconds=1))
            )
            await db.commit()
            assert await projection.auto_accept_due_candidates(tenant.id) == 1
            await db.refresh(low_item)
            assert low_item.status == "active" and low_item.review_status == "auto_accepted"

            # Entity key conflict freezes both values for user decision (no silent overwrite).
            await projection.remember(
                tenant.id, actor="me", text="用户在杭州工作", memory_type="profile",
                entity_key="user.location",
                evidence=[{"source_kind": "message", "source_id": "m11", "quote": "用户在杭州工作"}],
            )
            conflict = await pipeline.ingest_candidates(
                db, tenant.id, actor="me", sources=[_source("m12", "用户在成都工作")],
                candidates=[{
                    "memory_type": "profile", "space": "user_core",
                    "text": "用户在成都工作", "entity_key": "user.location",
                    "confidence": 0.9, "origin": "inferred",
                    "evidence": [{"source_kind": "message", "source_id": "m12", "quote": "用户在成都工作"}],
                }],
            )
            assert conflict["candidates"] == 1
            conflicts = await projection.list_conflicts(tenant.id)
            assert conflicts and any(len(g["items"]) >= 2 for g in conflicts)
            resolved = await projection.resolve_conflict(
                tenant.id, conflict["items"][0]["id"], actor="me", action="keep_new",
                note="以最新为准",
            )
            assert resolved["ok"] and len(resolved["active_ids"]) == 1
            active = await db.get(PersonalMemoryItem, resolved["active_ids"][0])
            await db.refresh(active)
            assert "成都" in active.text or "杭州" in active.text

    _with_db(run)


def test_worker_debounce_task_reflect_and_recovery():
    async def run(factory):
        tenant, user = await _seed(factory)
        async with factory() as db:
            now = datetime.now(timezone.utc)
            conversation = Conversation(
                id=uuid.uuid4(), title="Amy", mode="amy", user_id=user.id, meta={}
            )
            db.add(conversation)
            await db.flush()
            past = now - timedelta(minutes=20)
            db.add_all([
                Message(
                    id=uuid.uuid4(), conversation_id=conversation.id, role="user",
                    content="我以后都喜欢喝无糖乌龙茶", created_at=past, meta={},
                ),
                Message(
                    id=uuid.uuid4(), conversation_id=conversation.id, role="assistant",
                    content="好的，我记住了。", created_at=past, meta={},
                ),
            ])
            await db.commit()

            # Debounced schedules collapse into one pending job with updated run_after.
            job1 = await schedule_turn_extract(
                db, user=user, conversation_id=str(conversation.id),
                message_id="m-a", last_message_at=past, idle_seconds=600,
            )
            job2 = await schedule_turn_extract(
                db, user=user, conversation_id=str(conversation.id),
                message_id="m-b", last_message_at=past + timedelta(seconds=30),
                idle_seconds=600,
            )
            assert job1 is not None and job2 is not None and job1.id == job2.id
            assert job2.run_after >= past + timedelta(seconds=630)
            result = await process_job(db, job2, use_llm=False, now=now)
            assert result.get("messages", 0) >= 2
            items = await MemoryProjection(db).list_items(tenant.id, status="active")
            assert any("无糖乌龙茶" in it["text"] for it in items["items"])
            await db.refresh(conversation)
            assert conversation.meta.get("memory_processed_message_id")

            # A thread switched to inject_only/off after scheduling writes nothing.
            no_write = Conversation(
                id=uuid.uuid4(), title="Amy off", mode="amy", user_id=user.id,
                meta={"memory_mode": "inject_only"},
            )
            db.add(no_write)
            await db.flush()
            db.add(Message(
                id=uuid.uuid4(), conversation_id=no_write.id, role="user",
                content="我以后都喜欢吃青提蛋糕", created_at=past, meta={},
            ))
            await db.commit()
            blocked_job = await schedule_turn_extract(
                db, user=user, conversation_id=str(no_write.id),
                message_id="m-nowrite", last_message_at=past, idle_seconds=600,
            )
            blocked_result = await process_job(db, blocked_job, use_llm=False, now=now)
            assert blocked_result.get("skipped") == "no_messages"
            assert not any(
                "青提蛋糕" in it["text"]
                for it in (await MemoryProjection(db).list_items(tenant.id))["items"]
            )

            # Task report AAR-lite -> lesson candidate; task state is not stored as memory.
            task = PaTask(
                user_id=user.id, tenant_id=tenant.id, title="发布修复", goal="修复登录并发布",
                acceptance=[], stage="done",
            )
            db.add(task)
            await db.flush()
            report = PaTaskReport(
                task_id=task.id, state="ready",
                summary="发布成功。教训：以后发布前先验证回滚脚本再推送。",
                evidence={"summary": "回滚脚本已验证"},
            )
            db.add(report)
            await db.commit()
            reflect_job = await enqueue_task_reflect(
                db, user=user, task_id=str(task.id), report_id=str(report.id)
            )
            assert reflect_job is not None
            result = await process_job(db, reflect_job, use_llm=False)
            assert result.get("candidates", 0) >= 1
            assert result.get("ingest", {}).get("accepted", 0) >= 1, result.get("ingest", {}).get("rejected_reasons")
            listed = await MemoryProjection(db).list_items(tenant.id)
            lesson_texts = [it["text"] for it in listed["items"] if it["memory_type"] == "lesson"]
            assert any("回滚" in text for text in lesson_texts)
            assert not any("发布成功" == text for text in lesson_texts)

            # Startup recovery resets stale running jobs and retries.
            stale = await enqueue_job(
                db, tenant_id=tenant.id, user_id=user.id, job_type="manual_maintain",
                dedupe_key="stale-test", payload={}, run_after=now,
            )
            stale.status = "running"
            stale.locked_at = now - timedelta(hours=1)
            await db.commit()
            assert await recover_stale_jobs(db, stale_seconds=60) >= 1
            await db.refresh(stale)
            assert stale.status == "pending"

    _with_db(run)


def test_digest_recall_budgets_feedback_and_maintenance():
    async def run(factory):
        tenant, user = await _seed(factory)
        async with factory() as db:
            projection = MemoryProjection(db)
            now = datetime.now(timezone.utc)
            seed_items = []
            for idx in range(8):
                seed_items.append(await projection.remember(
                    tenant.id, actor="me", text=f"我喜欢第{idx}种茶和甜点口味{idx}",
                    memory_type="preference",
                    evidence=[{"source_kind": "message", "source_id": f"pref-{idx}", "quote": f"我喜欢第{idx}种茶"}],
                ))
            candidate = await projection.create_item(
                tenant.id, actor="me", memory_type="preference",
                text="我喜欢没确认的奶茶", evidence=[{"source_kind": "message", "source_id": "c1", "quote": "奶茶"}],
                status="candidate", review_status="pending", auto_accept_hours=72,
            )
            withheld = await projection.remember(
                tenant.id, actor="me", text="我不喜欢在深夜提工作", memory_type="boundary",
                evidence=[{"source_kind": "message", "source_id": "b1", "quote": "深夜"}],
            )
            await projection.withhold(tenant.id, withheld.id, actor="me")

            digest = await retrieval.memory_digest(db, tenant.id, max_chars=500)
            assert digest["chars"] <= 500
            assert len(digest["items"]) <= retrieval.DIGEST_MAX_ITEMS
            assert "memory_digest" in digest["prompt"]

            pack = await retrieval.recall_for_user(db, user, "甜点口味3", limit=4)
            assert len(pack["items"]) <= 4
            assert pack["chars"] <= retrieval.RECALL_MAX_CHARS
            assert all(it["status"] == "active" for it in pack["items"])
            assert all("奶茶" not in it["text"] for it in pack["items"])
            assert all("深夜" not in it["text"] for it in pack["items"])
            public = retrieval.public_items(pack)
            assert public and "text" not in public[0]

            # Feedback updates confidence/usage; wrong marks contested and excludes from recall.
            target = seed_items[3]
            await projection.feedback(
                tenant.id, target.id, user_id=user.id, actor="me",
                signal="helpful", note="有用",
            )
            item = await db.get(PersonalMemoryItem, target.id)
            await db.refresh(item)
            assert item.use_count == 1 and item.cited_count == 1
            await projection.feedback(
                tenant.id, target.id, user_id=user.id, actor="me",
                signal="wrong", note="记错了",
            )
            await db.refresh(item)
            assert item.status == "contested"
            pack2 = await retrieval.recall_for_user(db, user, "甜点口味3", limit=4)
            assert not any(it["id"] == target.id for it in pack2["items"])

            # Maintenance merges near-duplicates, archives stale, protects certified/pinned.
            dup1 = await projection.create_item(
                tenant.id, actor="me", memory_type="preference",
                text="咖啡要少糖不加奶", evidence=[{"source_kind": "message", "source_id": "d1", "quote": "咖啡要少糖不加奶"}],
                status="active", review_status="auto_accepted", origin="inferred", auto_accept_hours=None,
            )
            dup2 = await projection.create_item(
                tenant.id, actor="me", memory_type="preference",
                text="咖啡要少糖不加奶。", evidence=[{"source_kind": "message", "source_id": "d2", "quote": "咖啡要少糖不加奶。"}],
                status="active", review_status="auto_accepted", origin="inferred", auto_accept_hours=None,
            )
            stale = await projection.create_item(
                tenant.id, actor="me", memory_type="fact",
                text="很久以前的一次临时事实", evidence=[{"source_kind": "message", "source_id": "s1", "quote": "很久以前"}],
                status="active", review_status="auto_accepted", origin="inferred", auto_accept_hours=None,
            )
            await db.execute(
                update(PersonalMemoryItem).where(PersonalMemoryItem.id == stale.id)
                .values(created_at=now - timedelta(days=400), last_used_at=None)
            )
            certified = await projection.remember(
                tenant.id, actor="me", text="认证记忆：重要偏好不可自动改", memory_type="preference",
                evidence=[{"source_kind": "message", "source_id": "d3", "quote": "认证记忆：重要偏好不可自动改"}],
            )
            await db.execute(
                update(PersonalMemoryItem).where(PersonalMemoryItem.id == certified.id)
                .values(created_at=now - timedelta(days=400), last_used_at=None)
            )
            await db.commit()
            summary = await maintenance.run_maintenance(db, tenant.id, actor="me", now=now)
            assert summary["merged"] >= 1
            assert summary["archived"] >= 1
            await db.refresh(dup2)
            assert dup2.status == "superseded"
            await db.refresh(stale)
            assert stale.status == "archived"
            await db.refresh(certified)
            assert certified.status == "active"
            health = await maintenance.memory_health(db, tenant.id)
            assert health["total"] >= 1 and health["status"] in ("ok", "attention")

    _with_db(run)


def test_legacy_rebuild_and_route_registration():
    async def run(factory):
        tenant, user = await _seed(factory)
        async with factory() as db:
            service = PersonalService(db)
            note = await service.append(
                tenant.id,
                PersonalLedgerIn(text="记住我喜欢清淡口味", actor="me", kind="note",
                                 source="amy", provenance={"amy_confirmed": True}),
            )
            source = await service.append(
                tenant.id,
                PersonalLedgerIn(text="我决定以后默认先给结论", actor="me", kind="ask"),
            )
            await service.keep(
                tenant.id, __import__("src.personal.dto", fromlist=["PersonalKeepIn"]).PersonalKeepIn(
                    event_id=source["id"], why="stable preference"
                ), actor="me",
            )
            rebuilt = await MemoryProjection(db).rebuild(tenant.id)
            assert rebuilt["items"] >= 2
            listed = await MemoryProjection(db).list_items(tenant.id, status="active")
            texts = [x["text"] for x in listed["items"]]
            assert any("清淡口味" in t for t in texts)
            assert any("先给结论" in t for t in texts)
            # Recall fallback/legacy not broken; digest includes projected active.
            digest = await PersonalService(db).memory_digest(user)
            assert "memory_digest" in digest["prompt"]

    _with_db(run)
    paths = route_memory.routes
    route_paths = {getattr(r, "path", "") for r in paths}
    for expected in (
        "/personal/memory/digest",
        "/personal/memory/items",
        "/personal/memory/maintain",
        "/personal/memory/health",
        "/personal/memory/rebuild",
        "/personal/memory/settings",
        "/personal/memory/conflicts",
    ):
        assert expected in route_paths


def test_export_import_roundtrip_and_redaction():
    async def run(factory):
        tenant1, user1 = await _seed(factory)
        tenant2, user2 = await _seed(factory)
        async with factory() as db:
            projection = MemoryProjection(db)
            keep = await projection.remember(
                tenant1.id, actor="me", text="我喜欢喝乌龙茶", memory_type="preference",
                evidence=[{"source_kind": "message", "source_id": "e1", "quote": "我喜欢喝乌龙茶"}],
            )
            secret = await projection.remember(
                tenant1.id, actor="me", text="我的旧地址是保密路 1 号", memory_type="fact",
                evidence=[{"source_kind": "message", "source_id": "e2", "quote": "旧地址"}],
            )
            await projection.forget(tenant1.id, secret.id, actor="me", reason="搬迁")
            exported = await projection.export_data(tenant1.id)
            assert exported["format"] == "ametrine.memory.v1"
            assert exported["version"] == 1
            assert {it["id"] for it in exported["items"]} >= {keep.id, secret.id}
            forgotten = next(it for it in exported["items"] if it["id"] == secret.id)
            assert forgotten["status"] == "retracted" and forgotten["text"] == "[已忘记]"
            assert "保密路" not in str(exported)
            assert forgotten["evidence"][0]["source_kind"] == "tombstone"

            # dry-run validates without writing; then real import into an empty personal tenant.
            dry = await MemoryProjection(db).import_data(tenant2.id, exported, dry_run=True)
            assert dry["valid"] >= 1 and dry["imported"] == 0
            assert (await MemoryProjection(db).list_items(tenant2.id))["total"] == 0
            imported = await MemoryProjection(db).import_data(tenant2.id, exported, dry_run=False)
            assert imported["imported"] == dry["valid"] and imported["rejected"] == 0
            listed = await MemoryProjection(db).list_items(tenant2.id)
            texts = {it["text"] for it in listed["items"]}
            assert "我喜欢喝乌龙茶" in texts
            assert all("保密路" not in text for text in texts)
            assert all(it["origin"] == "imported" for it in listed["items"])
            assert all(it["trust_level"] == "untrusted" and it["tainted"] is True for it in listed["items"])
            # Imported active memories are quarantined as pending candidates: not injected until confirmed.
            imported_item = next(it for it in listed["items"] if it["text"] == "我喜欢喝乌龙茶")
            assert imported_item["status"] == "candidate"
            pack = await retrieval.recall_for_user(db, user2, "乌龙茶", limit=4)
            assert not any("乌龙茶" in it["text"] for it in pack["items"])
            accepted = await MemoryProjection(db).accept_candidate(
                tenant2.id, imported_item["id"], actor="me"
            )
            assert accepted.trust_level == "trusted" and accepted.tainted is False
            pack_after = await retrieval.recall_for_user(db, user2, "乌龙茶", limit=4)
            assert any("乌龙茶" in it["text"] for it in pack_after["items"])
            original_texts = [x["text"] for x in (await projection.list_items(tenant1.id))["items"]]
            assert any("乌龙茶" in text for text in original_texts)

    _with_db(run)


def test_export_import_rejects_bad_version_and_credentials():
    async def run(factory):
        tenant, user = await _seed(factory)
        async with factory() as db:
            projection = MemoryProjection(db)
            with pytest.raises(HTTPException) as bad_format:
                await projection.import_data(tenant.id, {"format": "nope", "items": []})
            assert bad_format.value.status_code == 422
            with pytest.raises(HTTPException) as bad_version:
                await projection.import_data(
                    tenant.id, {"format": "ametrine.memory.v1", "version": 2, "items": []}
                )
            assert bad_version.value.status_code == 422
            payload = {
                "format": "ametrine.memory.v1",
                "version": 1,
                "items": [
                    {
                        "memory_type": "fact",
                        "text": "我的密码是 hunter2",
                        "evidence": [{"source_kind": "message", "source_id": "c1", "quote": "密码"}],
                    },
                    {
                        "memory_type": "preference",
                        "text": "我喜欢早起",
                        "evidence": [],
                    },
                    {
                        "memory_type": "preference",
                        "text": "我喜欢喝绿茶",
                        "evidence": [{"source_kind": "message", "source_id": "c2", "quote": "我喜欢喝绿茶"}],
                    },
                ],
            }
            summary = await projection.import_data(tenant.id, payload, dry_run=False)
            assert summary["imported"] == 1 and summary["rejected"] == 2
            listed = await projection.list_items(tenant.id)
            assert [it["text"] for it in listed["items"]] == ["我喜欢喝绿茶"]

    _with_db(run)


def test_thread_memory_modes_affect_injection_and_writes_only():
    from src.amy.service import prepare_amy_turn
    from src.amy.soul_service import AmySoulService
    from src.chat.dto import ChatRequest
    from src.chat.history import ChatHistoryService
    from src.conversation.service import ConversationService
    from src.user.permissions.service import PermissionService

    async def run(factory):
        tenant, user = await _seed(factory)
        async with factory() as db:
            user = await db.get(User, user.id)
            await db.refresh(user)
            await AmySoulService(db).ensure_seed()
            await MemoryProjection(db).remember(
                tenant.id, actor="me", text="我喜欢喝乌龙茶", memory_type="preference",
                evidence=[{"source_kind": "message", "source_id": "seed-1", "quote": "我喜欢喝乌龙茶"}],
            )
            history = ChatHistoryService(db)
            personal = PersonalService(db)
            perms = PermissionService(db)

            async def turn(message, memory_mode=None, conversation_id=None):
                dto = ChatRequest(
                    message=message, surface="amy", memory_mode=memory_mode,
                    conversation_id=conversation_id,
                )
                pc = await prepare_amy_turn(
                    user=user, dto=dto, history_service=history,
                    perm_service=perms, personal_service=personal,
                )
                return pc, str(pc.conversation.id)

            # Default auto: injects digest and executes explicit remember immediately.
            pc, cid = await turn("记住我以后只喝无糖乌龙茶", memory_mode="auto")
            assert pc.memory_mode == "auto"
            assert "乌龙茶" in pc.personal.get("prompt", "")
            assert pc.memory_change and pc.memory_change["action"] == "remember"
            active = await MemoryProjection(db).list_items(tenant.id, status="active")
            assert any("无糖乌龙茶" in it["text"] for it in active["items"])
            assert len(active["items"]) >= 2

            # inject_only: still injects, but never writes (explicit command included).
            before = (await MemoryProjection(db).list_items(tenant.id))["total"]
            pc, _ = await turn("记住我对芒果过敏", memory_mode="inject_only", conversation_id=cid)
            assert pc.memory_mode == "inject_only"
            assert "乌龙茶" in pc.personal.get("prompt", "")
            assert pc.memory_change is None
            after = await MemoryProjection(db).list_items(tenant.id)
            assert after["total"] == before
            assert not any("芒果" in it["text"] for it in after["items"])

            # Mode persists on the thread and is returned by list_conversations.
            conv = await db.get(__import__("src.models", fromlist=["Conversation"]).Conversation, uuid.UUID(cid))
            await db.refresh(conv)
            assert (conv.meta or {}).get("memory_mode") == "inject_only"
            summaries = await ConversationService(db).list_conversations(user.id, "amy")
            matching = next(item for item in summaries if item["id"] == cid)
            assert matching["memory_mode"] == "inject_only"

            # Switching to off stops injection too; thread mode never changes global prefs.
            user_prefs_before = dict(user.preferences or {})
            pc, _ = await turn("记住我喜欢跑步", memory_mode="off", conversation_id=cid)
            assert pc.memory_mode == "off"
            assert pc.personal.get("prompt", "") == ""
            assert pc.memory_change is None
            await db.refresh(user)
            assert dict(user.preferences or {}) == user_prefs_before
            listed = await MemoryProjection(db).list_items(tenant.id)
            assert not any("跑步" in it["text"] for it in listed["items"])

            # Omitting memory_mode inherits the stored thread mode (off).
            pc, _ = await turn("你好", conversation_id=cid)
            assert pc.memory_mode == "off" and pc.personal.get("prompt", "") == ""

            # New thread defaults to auto again.
            pc, _ = await turn("你好")
            assert pc.memory_mode == "auto"

    _with_db(run)


def test_daily_scheduler_boundaries_and_health():
    from src.models import PersonalLedger
    from src.personal.worker import enqueue_job

    async def run(factory):
        tenant, user = await _seed(factory)
        async with factory() as db:
            # Empty tenant health is explicitly "empty".
            health0 = await maintenance.memory_health(db, tenant.id)
            assert health0["status"] == "empty" and health0["total"] == 0

            from zoneinfo import ZoneInfo
            tz = ZoneInfo("Asia/Shanghai")
            now = datetime.now(timezone.utc)
            local_day = now.astimezone(tz).date()
            day_start_utc = datetime(local_day.year, local_day.month, local_day.day, tzinfo=tz).astimezone(timezone.utc)
            # Ledger activity on the current local day, plus one outside the 7-day lookback.
            personal = PersonalService(db)
            today_ev = await personal.append(
                tenant.id, PersonalLedgerIn(text="今天做了计划", actor="me", source="test")
            )
            old_ev = await personal.append(
                tenant.id, PersonalLedgerIn(text="很久以前的记录", actor="me", source="test")
            )
            old_ts = day_start_utc - timedelta(days=10)
            await db.execute(
                update(PersonalLedger)
                .where(PersonalLedger.id == old_ev["id"], PersonalLedger.tenant_id == tenant.id)
                .values(occurred_at=old_ts, recorded_at=old_ts, valid_from=old_ts)
            )
            await db.commit()

            # Before 03:30 local the scheduler skips.
            early = day_start_utc + timedelta(hours=2)
            skipped = await maintenance.ensure_daily_jobs(db, now=early)
            assert skipped["created"] == 0 and skipped["skipped"] >= 1

            # After 03:30 local, create one daily job for the active day, idempotently.
            late = day_start_utc + timedelta(hours=4)
            created = await maintenance.ensure_daily_jobs(db, now=late, lookback_days=7)
            assert created["created"] == 1
            again = await maintenance.ensure_daily_jobs(db, now=late, lookback_days=7)
            assert again["created"] == 0 and again["skipped"] >= 1
            jobs = await MemoryProjection(db).db.execute(
                select(PersonalMemoryJob).where(
                    PersonalMemoryJob.tenant_id == tenant.id,
                    PersonalMemoryJob.job_type == "daily_maintain",
                )
            )
            rows = jobs.scalars().all()
            assert len(rows) == 1 and rows[0].status == "pending"
            result = await process_job(db, rows[0], use_llm=False, now=now)
            assert result.get("job_type") == "daily_maintain"
            await db.refresh(rows[0])
            assert rows[0].status == "done"

            health = await maintenance.memory_health(db, tenant.id)
            assert health["jobs"].get("done") == 1
            assert health["last_job"]["job_type"] == "daily_maintain"
            assert health["last_job"]["status"] == "done"

            # A failed last job surfaces as error in health.
            failed = await enqueue_job(
                db, tenant_id=tenant.id, user_id=user.id, job_type="manual_maintain",
                dedupe_key=f"fail-{uuid.uuid4().hex}", payload={},
            )
            failed.status = "failed"
            failed.last_error = "boom"
            await db.commit()
            health2 = await maintenance.memory_health(db, tenant.id)
            assert health2["status"] == "error"

    _with_db(run)


def test_task_profile_deep_research_is_template_not_intent():
    from src.pa.dto import AmyProposeIn
    from src.pa.service import _task_prompt

    body = AmyProposeIn(message="调研竞品并给出结论", task_profile="deep_research")
    assert body.task_profile == "deep_research"
    assert AmyProposeIn(message="普通任务").task_profile == "standard"
    with pytest.raises(Exception):
        AmyProposeIn(message="x", task_profile="invalid")  # type: ignore[arg-type]
    task = type("T", (), {"title": "调研", "goal": "对比", "acceptance": [], "meta": {"task_profile": "deep_research"}})()
    prompt = _task_prompt(task)
    assert "深度研究" in prompt and "来源" in prompt
    standard = type("T", (), {"title": "修复", "goal": "改 bug", "acceptance": [], "meta": {"task_profile": "standard"}})()
    assert "深度研究" not in _task_prompt(standard)


def test_memory_preferences_gate_auto_maintenance_and_ttl():
    from src.amy.soul_service import AmySoulService
    from src.chat.history import ChatHistoryService
    from src.models import Conversation, Message
    from src.personal.maintenance import ensure_daily_jobs
    from src.personal.worker import enqueue_task_reflect, schedule_turn_extract
    from src.user.preferences import user_memory_preferences

    async def run(factory):
        tenant, user = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, user.id)
            assert user_memory_preferences(owner)["auto_maintenance"] is True
            owner.preferences = {"memory": {"auto_maintenance": False, "auto_accept_hours": 24}}
            await db.commit()
            await db.refresh(owner)
            assert user_memory_preferences(owner)["auto_maintenance"] is False

            # Automatic triggers are skipped when auto maintenance is off.
            conv = Conversation(
                id=uuid.uuid4(), title="Amy", mode="amy", user_id=owner.id, meta={}
            )
            db.add(conv)
            await db.flush()
            past = datetime.now(timezone.utc) - timedelta(minutes=30)
            db.add(Message(
                id=uuid.uuid4(), conversation_id=conv.id, role="user",
                content="我以后喜欢喝无糖乌龙茶", created_at=past, meta={},
            ))
            await db.commit()
            assert await schedule_turn_extract(
                db, user=owner, conversation_id=str(conv.id),
                message_id="m-off", last_message_at=past, idle_seconds=600,
            ) is None
            task = PaTask(
                user_id=owner.id, tenant_id=tenant.id, title="测试", goal="测试",
                acceptance=[], stage="done",
            )
            db.add(task)
            await db.flush()
            assert await enqueue_task_reflect(
                db, user=owner, task_id=str(task.id)
            ) is None

            # Daily scheduler skips auto-maintenance-off users even with ledger activity.
            await PersonalService(db).append(
                tenant.id,
                PersonalLedgerIn(text="今天做了计划", actor="me", source="test"),
            )
            tz = ZoneInfo("Asia/Shanghai")
            now_local = datetime.now(timezone.utc).astimezone(tz)
            day_start = datetime(
                now_local.year, now_local.month, now_local.day, tzinfo=tz
            ).astimezone(timezone.utc)
            daily = await ensure_daily_jobs(db, now=day_start + timedelta(hours=4))
            assert daily["created"] == 0

            # Explicit remember still works while auto maintenance is off.
            explicit = await pipeline.handle_explicit_command(
                db, user=owner, tenant_id=tenant.id, text="记住我喜欢喝乌龙茶",
                source=_source("explicit-off", "记住我喜欢喝乌龙茶"),
            )
            assert explicit and explicit["action"] == "remember"
            active = await MemoryProjection(db).list_items(tenant.id, status="active")
            assert any("乌龙茶" in it["text"] for it in active["items"])

            # A job queued while on is skipped at execution if the owner turned auto mode off.
            owner.preferences = {"memory": {"auto_maintenance": True, "auto_accept_hours": 24}}
            await db.commit()
            job = await schedule_turn_extract(
                db, user=owner, conversation_id=str(conv.id),
                message_id="m-on", last_message_at=past, idle_seconds=600,
            )
            assert job is not None
            owner.preferences = {"memory": {"auto_maintenance": False, "auto_accept_hours": 24}}
            await db.commit()
            result = await process_job(db, job, use_llm=False)
            assert result.get("skipped") == "auto_maintenance_off"

            # Per-user auto-accept TTL is honored; 0 means never auto-accept.
            owner.preferences = {"memory": {"auto_accept_hours": 24}}
            await db.commit()
            user_pref = user_memory_preferences(owner)
            assert user_pref["auto_accept_hours"] == 24
            sources = [_source("m-ttl", "用户以后喜欢喝茉莉花茶")]
            cand = [{
                "memory_type": "preference", "space": "user_core",
                "text": "用户以后喜欢喝茉莉花茶", "confidence": 0.8,
                "origin": "inferred",
                "evidence": [{"source_kind": "message", "source_id": "m-ttl", "quote": "用户以后喜欢喝茉莉花茶"}],
            }]
            before = datetime.now(timezone.utc)
            res24 = await pipeline.ingest_candidates(
                db, tenant.id, actor="me", sources=sources, candidates=cand,
                auto_accept_ttl=24,
            )
            item24 = await db.get(PersonalMemoryItem, res24["items"][0]["id"])
            assert item24.status == "candidate" and item24.auto_accept_at is not None
            deadline = ensure_aware(item24.auto_accept_at)
            assert timedelta(hours=23) <= deadline - before <= timedelta(hours=25)
            res0 = await pipeline.ingest_candidates(
                db, tenant.id, actor="me", sources=sources,
                candidates=[{**cand[0], "text": "用户以后只喝白开水"}],
                auto_accept_ttl=0,
            )
            item0 = await db.get(PersonalMemoryItem, res0["items"][0]["id"])
            assert item0.status == "candidate" and item0.auto_accept_at is None

    _with_db(run)


def test_ledger_human_views_hide_memory_trace_snapshots():
    async def run(factory):
        tenant, user = await _seed(factory)
        async with factory() as db:
            projection = MemoryProjection(db)
            row = await projection.remember(
                tenant.id, actor="me", text="我的旧地址是保密路 1 号", memory_type="fact",
                evidence=[{"source_kind": "message", "source_id": "led-1", "quote": "旧地址"}],
            )
            await projection.forget(tenant.id, row.id, actor="me", reason="搬迁")
            service = PersonalService(db)
            all_rows = await service.payloads(tenant.id)
            assert any(r.get("kind") == "memory" for r in all_rows)
            human = await service.payloads(tenant.id, human_only=True)
            assert all(r.get("kind") != "memory" for r in human)
            assert not any("保密路" in str(r) for r in human)
            # Search must not return internal memory traces or old snapshots.
            found = await service.search(tenant.id, "memory")
            assert all(r.get("kind") != "memory" for r in found)
            assert not any("保密路" in str(r) for r in found)
            # Raw service.payloads still exposes full history for rebuild/backup internals.
            assert any("保密路" in str(r) for r in all_rows)

    _with_db(run)


def test_timeline_archive_restore_and_maintenance_rollback():
    from src.personal.maintenance import public_job_summary, rollback_maintenance

    async def run(factory):
        tenant, user = await _seed(factory)
        async with factory() as db:
            projection = MemoryProjection(db)
            t0 = datetime(2026, 1, 10, tzinfo=timezone.utc)
            ep1 = await projection.create_item(
                tenant.id, actor="me", memory_type="episode", space="relationship:amy",
                text="第一次一起看完一部电影", observed_at=t0,
                evidence=[{"source_kind": "message", "source_id": "ep-1", "quote": "看电影"}],
                origin="user_stated", status="active", review_status="confirmed",
                certified=True, auto_accept_hours=None,
            )
            ritual = await projection.create_item(
                tenant.id, actor="me", memory_type="ritual", space="relationship:amy",
                text="每周五晚上一起喝茶", observed_at=t0 + timedelta(days=40),
                evidence=[{"source_kind": "message", "source_id": "rit-1", "quote": "每周五喝茶"}],
                origin="user_stated", status="active", review_status="confirmed",
                certified=True, auto_accept_hours=None,
            )
            unrelated = await projection.remember(
                tenant.id, actor="me", text="我喜欢喝乌龙茶", memory_type="preference",
                evidence=[{"source_kind": "message", "source_id": "pref-1", "quote": "乌龙茶"}],
            )
            archived = await projection.create_item(
                tenant.id, actor="me", memory_type="promise", space="relationship:amy",
                text="答应下次一起去看海", observed_at=t0 + timedelta(days=10),
                evidence=[{"source_kind": "message", "source_id": "pro-1", "quote": "看海"}],
                origin="user_stated", status="active", review_status="confirmed",
                certified=True, auto_accept_hours=None,
            )
            await projection.archive_item(tenant.id, archived.id, actor="me")
            retracted = await projection.create_item(
                tenant.id, actor="me", memory_type="episode", space="relationship:amy",
                text="已忘记的旧经历", observed_at=t0 + timedelta(days=20),
                evidence=[{"source_kind": "message", "source_id": "ret-1", "quote": "旧经历"}],
                origin="user_stated", status="active", review_status="confirmed",
                certified=True, auto_accept_hours=None,
            )
            await projection.forget(tenant.id, retracted.id, actor="me", reason="test")

            tl = await projection.timeline(tenant.id)
            ids = [it["id"] for it in tl["items"]]
            assert ids == [ritual.id, archived.id, ep1.id]
            assert unrelated.id not in ids and retracted.id not in ids
            assert tl["total"] == 3
            # Restoring an archived item makes it active again.
            restored = await projection.restore_archived(tenant.id, archived.id, actor="me")
            assert restored.status == "active"

            # Maintenance rollback restores pre-maintenance snapshots and protects later edits.
            dup1 = await projection.create_item(
                tenant.id, actor="me", memory_type="preference",
                text="咖啡要少糖不加奶", evidence=[{"source_kind": "message", "source_id": "d1", "quote": "咖啡要少糖不加奶"}],
                status="active", review_status="auto_accepted", origin="inferred", auto_accept_hours=None,
            )
            dup2 = await projection.create_item(
                tenant.id, actor="me", memory_type="preference",
                text="咖啡要少糖不加奶。", evidence=[{"source_kind": "message", "source_id": "d2", "quote": "咖啡要少糖不加奶。"}],
                status="active", review_status="auto_accepted", origin="inferred", auto_accept_hours=None,
            )
            stale = await projection.create_item(
                tenant.id, actor="me", memory_type="fact",
                text="很久以前的一次临时事实", evidence=[{"source_kind": "message", "source_id": "s1", "quote": "很久以前"}],
                status="active", review_status="auto_accepted", origin="inferred", auto_accept_hours=None,
            )
            now = datetime.now(timezone.utc)
            await db.execute(
                update(PersonalMemoryItem).where(PersonalMemoryItem.id == stale.id)
                .values(created_at=now - timedelta(days=400), last_used_at=None)
            )
            await db.commit()
            summary = await maintenance.run_maintenance(db, tenant.id, actor="me", now=now)
            assert summary["merged"] >= 1 and summary["archived"] >= 1
            assert summary["changes"]
            job = PersonalMemoryJob(
                id=f"job-{uuid.uuid4().hex[:20]}", tenant_id=tenant.id, user_id=user.id,
                job_type="manual_maintain", status="done", dedupe_key=f"rb-{uuid.uuid4().hex}",
                payload={}, result_summary=summary,
            )
            db.add(job)
            await db.commit()
            await db.refresh(dup2)
            await db.refresh(stale)
            assert dup2.status == "superseded" and stale.status == "archived"
            view = public_job_summary(summary)
            assert "changes" not in view and view["rollback_available"] is True
            assert view["change_count"] == len(summary["changes"])

            rolled = await rollback_maintenance(db, tenant.id, job, actor="me")
            assert rolled["rolled_back"] >= 1 and rolled["skipped"] == []
            await db.refresh(dup2)
            await db.refresh(stale)
            await db.refresh(dup1)
            assert dup2.status == "active" and stale.status == "active"
            assert dup1.status == "active"
            # Rollback is append-only audited and cannot run twice.
            traces = (
                await db.execute(
                    select(PersonalLedger).where(
                        PersonalLedger.tenant_id == tenant.id,
                        PersonalLedger.kind == "memory",
                    )
                )
            ).scalars().all()
            assert any((t.provenance or {}).get("memory_op") == "rollback_maintenance" for t in traces)
            with pytest.raises(HTTPException) as again:
                await rollback_maintenance(db, tenant.id, job, actor="me")
            assert again.value.status_code == 409

    _with_db(run)
    route_paths = {getattr(r, "path", "") for r in route_memory.routes}
    for expected in (
        "/personal/memory/timeline",
        "/personal/memory/items/{item_id}/restore-archived",
        "/personal/memory/items/{item_id}/erase",
        "/personal/memory/jobs/{job_id}/rollback",
    ):
        assert expected in route_paths


def test_manual_erase_requires_backup_scrubs_live_copies_and_isolated_from_llm(tmp_path, monkeypatch):
    from src.offline import backup as backup_module
    from src.offline.backup import BackupService
    from src.models import (
        BuildEvent, BuildInput, BuildSession, BuildWorkspace,
        PaTask, PaTaskEvent, PaTaskInput, PersonalMemoryFeedback, PluginAudit,
    )
    from src.personal.erase import erase_memory_item

    monkeypatch.setattr(backup_module, "doc_addr", str(tmp_path))

    async def run(factory):
        tenant, user = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, user.id)
            owner_id = owner.id
            projection = MemoryProjection(db)
            base_secret = "我最喜欢的秘密是蓝莓蛋糕"
            secret = base_secret + "，还有周末一起做甜点" * 20
            item = await projection.remember(
                tenant.id, actor="me", text=secret, memory_type="preference",
                evidence=[{"source_kind": "message", "source_id": "src-msg-1", "quote": secret}],
            )
            item_id, item_hash = item.id, item.content_hash
            await projection.feedback(
                tenant.id, item_id, user_id=owner.id, actor="me",
                signal="helpful", note=secret,
            )
            job = PersonalMemoryJob(
                id=f"job-{uuid.uuid4().hex[:20]}", tenant_id=tenant.id, user_id=owner.id,
                job_type="manual_maintain", status="done",
                dedupe_key=f"erase-job-{uuid.uuid4().hex}", payload={},
                result_summary={
                    "auto_accepted": 0,
                    "changes": [{"op": "archive", "item_id": item_id, "before": item_to_dict(item)}],
                    "ingest": {"items": [{"id": item_id, "text": secret}]},
                },
            )
            db.add(job)
            job_id = job.id
            task = PaTask(
                user_id=owner.id, tenant_id=tenant.id, title="任务", goal="检查",
                acceptance=[], stage="done",
                context_refs=[
                    {"type": "personal_quote", "event_id": item_id, "label": secret},
                    {"type": "kb_database", "name": "kb"},
                ],
                context_text=secret,
                meta={
                    "memory_snapshot": [
                        {"event_id": item_id, "excerpt": secret, "hash": "x"},
                        # Truncated copy with a wrong id: prefix scrubbing must catch it too.
                        {"event_id": "unrelated-event", "excerpt": secret[:160], "hash": "y"},
                    ],
                    "task_profile": "standard",
                },
            )
            db.add(task)
            await db.flush()
            task_id = task.id
            task_input = PaTaskInput(
                task_id=task_id, request_id="req-erase-1", kind="prompt",
                text="检查任务", context_refs=task.context_refs, status="delivered",
            )
            db.add(task_input)
            await db.flush()
            task_input_id = task_input.id
            workspace = BuildWorkspace(
                user_id=owner.id, tenant_id=tenant.id, name="erase-test",
                path=f"/tmp/erase-{uuid.uuid4().hex[:8]}",
                root_path=f"/tmp/erase-{uuid.uuid4().hex[:8]}", slug="erase-test",
            )
            db.add(workspace)
            await db.flush()
            build_session = BuildSession(
                workspace_id=workspace.id, tenant_id=tenant.id, user_id=owner.id,
                title="erase build", kind="build",
            )
            db.add(build_session)
            await db.flush()
            build_session_id = build_session.id
            build_input = BuildInput(
                session_id=build_session_id, mode="queue", status="pending",
                text="检查任务",
                meta={
                    "context_text": secret,
                    "context_refs": [{"type": "personal_quote", "event_id": item_id, "label": secret}],
                },
            )
            db.add(build_input)
            await db.flush()
            build_input_id = build_input.id
            build_event = BuildEvent(
                session_id=build_session_id, seq=1, type="ametrine/prompt",
                payload={
                    "text": "检查任务",
                    "context_refs": [{"type": "personal_quote", "event_id": item_id, "label": secret}],
                    "data": {"text": secret},
                },
            )
            db.add(build_event)
            await db.flush()
            build_event_id = build_event.id
            event = PaTaskEvent(
                task_id=task.id, seq=1, type="task/created",
                payload={"context_refs": task.context_refs, "text": secret},
            )
            db.add(event)
            await db.flush()
            event_id = event.id
            legacy_secret = "旧笔记秘密内容"
            legacy_note = await PersonalService(db).append(
                tenant.id, PersonalLedgerIn(
                    text=legacy_secret, actor="me", kind="note", source="amy",
                    provenance={"amy_confirmed": True},
                ),
            )
            await db.commit()
            await projection.rebuild(tenant.id)
            legacy_items = (
                await projection.list_items(tenant.id, q=legacy_secret)
            )["items"]
            assert legacy_items
            legacy_item_id = legacy_items[0]["id"]

            # Only retracted items can be erased; confirm=true is mandatory.
            with pytest.raises(HTTPException) as active_err:
                await erase_memory_item(
                    db, user=owner, tenant_id=tenant.id, item_id=item_id, confirm=True
                )
            assert active_err.value.status_code == 409
            await projection.forget(tenant.id, item_id, actor="me")
            await projection.forget(tenant.id, legacy_item_id, actor="me")
            with pytest.raises(HTTPException) as no_confirm:
                await erase_memory_item(
                    db, user=owner, tenant_id=tenant.id, item_id=item_id, confirm=False
                )
            assert no_confirm.value.status_code == 422

            # Erase path must never call the default extractor/LLM.
            import src.personal.pipeline as pipeline_mod

            def explode(*_a, **_k):
                raise AssertionError("erase must not call LLM")

            monkeypatch.setattr(pipeline_mod, "_default_llm_call", explode)

            result = await erase_memory_item(
                db, user=owner, tenant_id=tenant.id, item_id=item_id,
                confirm=True, reason="privacy",
            )
            assert result["ok"] and result["erased_traces"] >= 1
            backup_name = result["backup"]["name"]
            assert (tmp_path / "offline_backups" / backup_name).is_file()
            assert (await BackupService(db).verify(tenant.id, backup_name))["ok"] is True
            backup_payload = await BackupService(db).decrypt(tenant.id, backup_name)
            # Pre-erase encrypted backup remains a recoverable historical copy.
            assert any(secret in str(row) for row in backup_payload["ledger"])

            assert await db.get(PersonalMemoryItem, item_id) is None
            service = PersonalService(db)
            assert (await service.verify(tenant.id))["verdict"] == "ledger_ok"
            all_rows = await service.payloads(tenant.id)
            assert secret not in str(all_rows)
            markers = [
                r for r in all_rows
                if r.get("kind") == "memory"
                and (r.get("provenance") or {}).get("memory_op") == "erase"
            ]
            assert markers and markers[0]["provenance"]["memory_id"] == item_id
            assert markers[0]["provenance"]["content_hash"] == item_hash
            assert "snapshot" not in markers[0]["provenance"]
            assert markers[0]["provenance"]["backup_name"] == backup_name

            db.expire_all()
            job_ref = await db.get(PersonalMemoryJob, job_id)
            task_ref = await db.get(PaTask, task_id)
            event_ref = await db.get(PaTaskEvent, event_id)
            task_input_ref = await db.get(PaTaskInput, task_input_id)
            build_input_ref = await db.get(BuildInput, build_input_id)
            build_event_ref = await db.get(BuildEvent, build_event_id)
            assert secret not in json.dumps(job_ref.result_summary, ensure_ascii=False)
            assert secret not in json.dumps(task_ref.meta, ensure_ascii=False)
            assert secret not in json.dumps(task_ref.context_refs, ensure_ascii=False)
            assert secret not in str(task_ref.context_text or "")
            assert secret not in json.dumps(event_ref.payload, ensure_ascii=False)
            assert secret[:160] not in json.dumps(task_ref.meta, ensure_ascii=False)
            assert secret not in json.dumps(task_input_ref.context_refs, ensure_ascii=False)
            assert secret not in json.dumps(build_input_ref.meta, ensure_ascii=False)
            assert "context_text" not in (build_input_ref.meta or {})
            assert secret not in json.dumps(build_event_ref.payload, ensure_ascii=False)
            audits = (
                await db.execute(
                    select(PluginAudit).where(
                        PluginAudit.tenant_id == tenant.id,
                        PluginAudit.action == "erase",
                    )
                )
            ).scalars().all()
            assert audits and audits[0].detail.get("backup_name") == backup_name
            assert secret not in json.dumps(audits[0].detail, ensure_ascii=False)
            remaining_feedback = (
                await db.execute(
                    select(PersonalMemoryFeedback).where(
                        PersonalMemoryFeedback.item_id == item_id
                    )
                )
            ).scalars().all()
            assert remaining_feedback == []

            # Rebuild does not resurrect the erased item; LLM-visible paths contain nothing.
            await projection.rebuild(tenant.id)
            assert await db.get(PersonalMemoryItem, item_id) is None
            assert not (await projection.list_items(tenant.id, q=secret))["items"]
            owner = await db.get(User, owner_id)
            await db.refresh(owner)
            ctx = await service.context_for(owner)
            rec = await service.recall(owner, secret, limit=4)
            digest = await service.memory_digest(owner)
            assert secret not in str(ctx) and secret not in str(rec) and secret not in str(digest)
            captured_prompts: list[str] = []

            def fake_llm(prompt: str) -> str:
                captured_prompts.append(prompt)
                return '{"candidates":[]}'

            existing = await pipeline_mod._active_existing(projection, tenant.id)
            await pipeline_mod.extract_candidates(
                [_source("probe", "我以后喜欢喝薄荷茶")], existing,
                llm_call=fake_llm, use_llm=True,
            )
            assert captured_prompts and secret not in captured_prompts[0]

            # Automatic re-ingest of the same content stays suppressed.
            ingest = await pipeline.ingest_candidates(
                db, tenant.id, actor="me", sources=[_source("re-add", secret)],
                candidates=[{
                    "memory_type": "preference", "space": "user_core", "text": secret,
                    "confidence": 0.8, "origin": "user_stated",
                    "evidence": [{"source_kind": "message", "source_id": "re-add", "quote": secret}],
                }],
            )
            assert ingest["accepted"] == 0
            assert "erased_content" in ingest["rejected_reasons"]
            # Same text under a different type/entity_key is still suppressed by text hash.
            ingest_variant = await pipeline.ingest_candidates(
                db, tenant.id, actor="me", sources=[_source("re-add2", secret)],
                candidates=[{
                    "memory_type": "fact", "space": "user_core", "text": secret,
                    "entity_key": "other.entity", "confidence": 0.8, "origin": "inferred",
                    "evidence": [{"source_kind": "message", "source_id": "re-add2", "quote": secret}],
                }],
            )
            assert ingest_variant["accepted"] == 0
            assert "erased_content" in ingest_variant["rejected_reasons"]
            # Explicit user remember may recreate it as a fresh card.
            explicit = await pipeline.handle_explicit_command(
                db, user=owner, tenant_id=tenant.id, text=f"记住{secret}",
                source=_source("explicit-readd", secret),
            )
            assert explicit and explicit["action"] == "remember"
            recreated = explicit["changed"][0]
            assert recreated["id"] != item_id and recreated["status"] == "active"

            # Erasing a legacy confirmed note also scrubs the note row and closes fallback.
            legacy_erase = await erase_memory_item(
                db, user=owner, tenant_id=tenant.id, item_id=legacy_item_id, confirm=True
            )
            assert legacy_erase["ok"]
            all_rows2 = await service.payloads(tenant.id)
            assert legacy_secret not in str(all_rows2)
            assert (await service.verify(tenant.id))["verdict"] == "ledger_ok"
            await projection.rebuild(tenant.id)
            owner = await db.get(User, owner_id)
            await db.refresh(owner)
            ctx2 = await service.context_for(owner)
            rec2 = await service.recall(owner, legacy_secret, limit=4)
            assert legacy_secret not in str(ctx2) and legacy_secret not in str(rec2)
            # The explicitly re-remembered item survived rebuild.
            assert await db.get(PersonalMemoryItem, recreated["id"]) is not None

    _with_db(run)

def test_memory_llm_budget_and_toggle_in_worker_and_health():
    from src.models import PersonalMemoryUsage
    from src.personal.usage import memory_llm_status

    async def run(factory):
        tenant, user = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, user.id)
            owner.preferences = {
                "memory": {
                    "auto_maintenance": True,
                    "llm_extraction": True,
                    "daily_llm_limit": 1,
                    "auto_accept_hours": 72,
                }
            }
            await db.commit()

            async def make_job(tag: str, text: str):
                conv = Conversation(
                    id=uuid.uuid4(), title=f"Amy {tag}", mode="amy",
                    user_id=owner.id, meta={"memory_mode": "auto"},
                )
                db.add(conv)
                await db.flush()
                past = datetime.now(timezone.utc) - timedelta(minutes=30)
                db.add(Message(
                    id=uuid.uuid4(), conversation_id=conv.id, role="user",
                    content=text, created_at=past, meta={},
                ))
                await db.commit()
                job = await schedule_turn_extract(
                    db, user=owner, conversation_id=str(conv.id),
                    message_id=f"m-{tag}", last_message_at=past, idle_seconds=600,
                )
                assert job is not None
                return job

            calls: list[str] = []

            def fake_llm(prompt: str) -> str:
                calls.append(prompt)
                return '{"candidates":[]}'

            job1 = await make_job("budget-1", "我以后喜欢喝薄荷茶")
            result1 = await process_job(db, job1, llm_call=fake_llm, use_llm=True)
            assert result1["prefilter"]["llm_allowed"] is True
            assert len(calls) == 1
            from src.personal.usage import user_local_day_key

            usage = await db.get(
                PersonalMemoryUsage, (tenant.id, owner.id, user_local_day_key(owner))
            )
            assert usage is not None and usage.llm_calls == 1

            # Budget exhausted for the rest of the local day: rules still run, no model call.
            job2 = await make_job("budget-2", "我以后喜欢喝茉莉花茶")
            result2 = await process_job(db, job2, llm_call=fake_llm, use_llm=True)
            assert result2["prefilter"]["llm_allowed"] is False
            assert result2["prefilter"]["llm_skipped"] == "daily_limit"
            assert len(calls) == 1
            # Rule fallback still produced an item despite LLM budget exhaustion.
            assert any(
                "茉莉花茶" in it["text"]
                for it in (await MemoryProjection(db).list_items(tenant.id))["items"]
            )
            status = await memory_llm_status(db, tenant_id=tenant.id, user=owner)
            assert status["used_today"] == 1 and status["daily_limit"] == 1
            assert status["remaining"] == 0 and status["enabled"] is True
            health = await maintenance.memory_health(db, tenant.id, user=owner)
            assert health["llm"]["used_today"] == 1 and health["llm"]["daily_limit"] == 1

            # Turning model extraction off skips LLM even with calls left.
            owner.preferences = {
                "memory": {
                    "auto_maintenance": True,
                    "llm_extraction": False,
                    "daily_llm_limit": 10,
                }
            }
            await db.commit()
            job3 = await make_job("budget-3", "我以后喜欢喝桂花茶")
            result3 = await process_job(db, job3, llm_call=fake_llm, use_llm=True)
            assert result3["prefilter"]["llm_allowed"] is False
            assert result3["prefilter"]["llm_skipped"] == "disabled"
            assert len(calls) == 1
            status_off = await memory_llm_status(db, tenant_id=tenant.id, user=owner)
            assert status_off["enabled"] is False

    _with_db(run)


def test_memory_preferences_block_applies_to_pa_prompt_and_build_context(monkeypatch):
    from types import SimpleNamespace
    from src.build import controller as build_controller
    from src.agent import runtime_context as runtime_context_module
    from src.pa.service import _task_prompt
    from src.user.preferences import apply_memory_preferences_to_prompt

    user = SimpleNamespace(
        id=7,
        name="tester",
        is_active=True,
        preferences={
            "memory": {
                "llm_extraction": False,
                "daily_llm_limit": 5,
                "injection": {
                    "style": "concise",
                    "proactive_mentions": False,
                    "sensitive_default": "avoid",
                    "custom": "别主动追问旧事",
                },
            }
        },
    )
    task = SimpleNamespace(
        title="整理计划", goal="整理本周计划", acceptance=["给出清单"],
        meta={"task_profile": "standard"},
    )
    prompt, meta = apply_memory_preferences_to_prompt(_task_prompt(task), user)
    assert "<memory_preferences>" in prompt and "简洁直接" in prompt
    assert "不要主动提起" in prompt and "别主动追问旧事" in prompt
    assert meta["memory_preferences_hash"]
    assert meta["memory_llm_extraction"] is False
    assert meta["memory_daily_llm_limit"] == 5
    # Re-applying replaces rather than duplicates the low-authority block.
    again, _ = apply_memory_preferences_to_prompt(prompt, user)
    assert again.count("<memory_preferences>") == 1

    class _FakeDB:
        async def get(self, model, key):
            return user if int(key) == user.id else None

    class _FakePersonal:
        def __init__(self, db):
            self.db = db

        async def context_for(self, current_user, **_kwargs):
            return {"prompt": "已有记忆 [ev-000001]", "event_ids": ["ev-000001"]}

    class _FakeActivity:
        def __init__(self, db):
            self.db = db

        async def list(self, current_user, limit=15):
            return []

    async def _grant(*_a, **_k):
        return SimpleNamespace(user_id=user.id, session_id=None)

    monkeypatch.setattr(runtime_context_module, "PersonalService", _FakePersonal)
    monkeypatch.setattr(runtime_context_module, "ActivityService", _FakeActivity)
    monkeypatch.setattr(build_controller.gateway, "authorize_grant", _grant)
    request = SimpleNamespace(headers={"authorization": "Bearer test-token"})
    out = asyncio.run(build_controller.build_context(request, "all", _FakeDB()))
    assert "已有记忆" in out["personal_context"]
    assert "<memory_preferences>" in out["personal_context"]
    assert out["memory_preferences"]["memory_preferences_hash"] == meta["memory_preferences_hash"]
    assert len(out["personal_context"]) <= 8000
    # Activity-only section does not inject memory preferences.
    only_activity = asyncio.run(build_controller.build_context(request, "activity", _FakeDB()))
    assert "memory_preferences" not in only_activity

def test_multi_companion_spaces_isolation_and_chat_binding():
    from src.amy.service import prepare_amy_turn
    from src.amy.soul_service import AmySoulService
    from src.chat.dto import ChatRequest
    from src.chat.history import ChatHistoryService
    from src.conversation.service import ConversationService
    from src.personal.companions import (
        create_companion,
        get_companion,
        list_companions,
        normalize_companion_id,
        update_companion,
    )
    from src.user.permissions.service import PermissionService

    async def run(factory):
        tenant, user = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, user.id)
            await db.refresh(owner)
            await AmySoulService(db).ensure_seed()
            rows = await list_companions(db, tenant.id)
            assert [r.companion_id for r in rows] == ["amy"]
            lin = await create_companion(
                db, tenant.id, name="Lin", tagline="温柔简洁", color="sky"
            )
            assert lin.companion_id == "lin"
            assert [r.companion_id for r in (await list_companions(db, tenant.id))] == ["amy", "lin"]

            projection = MemoryProjection(db)
            await projection.remember(
                tenant.id, actor="me", text="我喜欢喝乌龙茶", memory_type="preference",
                space="user_core",
                evidence=[{"source_kind": "message", "source_id": "shared-1", "quote": "乌龙茶"}],
            )
            await projection.create_item(
                tenant.id, actor="me", memory_type="episode", space="relationship:amy",
                text="第一次和 Amy 在雨天认识",
                evidence=[{"source_kind": "message", "source_id": "ev-amy-1", "quote": "雨天"}],
                origin="user_stated", status="active", review_status="confirmed",
                certified=True, auto_accept_hours=None,
            )
            await projection.create_item(
                tenant.id, actor="me", memory_type="episode", space="relationship:lin",
                text="第一次和 Lin 去看海",
                evidence=[{"source_kind": "message", "source_id": "ev-lin-1", "quote": "看海"}],
                origin="user_stated", status="active", review_status="confirmed",
                certified=True, auto_accept_hours=None, observed_at=datetime.now(timezone.utc),
            )
            service = PersonalService(db)
            amy_ctx = await service.context_for(owner, companion_id="amy")
            lin_ctx = await service.context_for(owner, companion_id="lin")
            none_ctx = await service.context_for(owner, companion_id=None)
            assert "乌龙茶" in amy_ctx["prompt"] and "雨天认识" in amy_ctx["prompt"]
            assert "Lin" not in amy_ctx["prompt"] and "去看海" not in amy_ctx["prompt"]
            assert "Lin 去看海" in lin_ctx["prompt"] and "雨天认识" not in lin_ctx["prompt"]
            assert "乌龙茶" in lin_ctx["prompt"]
            assert "乌龙茶" in none_ctx["prompt"]
            assert "去看海" not in none_ctx["prompt"] and "雨天认识" not in none_ctx["prompt"]
            assert "乌龙茶" in (await service.recall(owner, "乌龙茶", companion_id="lin"))["prompt"]
            assert "去看海" not in (await service.recall(owner, "看海", companion_id="amy"))["prompt"]
            assert "去看海" in (await service.recall(owner, "看海", companion_id="lin"))["prompt"]
            tl = await projection.timeline(tenant.id, space="relationship:lin")
            assert {it["space"] for it in tl["items"]} == {"relationship:lin"}
            assert any("去看海" in it["text"] for it in tl["items"])

            # Default Amy cannot be archived; another companion archives/restores.
            with pytest.raises(HTTPException) as amy_archive:
                await update_companion(db, tenant.id, "amy", archived=True)
            assert amy_archive.value.status_code == 409
            archived = await update_companion(db, tenant.id, "lin", archived=True)
            assert archived.archived_at is not None
            with pytest.raises(HTTPException) as archived_chat:
                await get_companion(db, tenant.id, "lin", allow_archived=False)
            assert archived_chat.value.status_code == 409
            restored = await update_companion(db, tenant.id, "lin", archived=False)
            assert restored.archived_at is None

            # New chat binds companion; existing thread cannot switch; explicit memory routes to companion space.
            history = ChatHistoryService(db)
            personal = PersonalService(db)
            perms = PermissionService(db)
            pc_lin = await prepare_amy_turn(
                user=owner,
                dto=ChatRequest(message="你好", surface="amy", companion_id="lin"),
                history_service=history, perm_service=perms, personal_service=personal,
            )
            assert pc_lin.companion_id == "lin" and pc_lin.companion_name == "Lin"
            assert "<companion_profile>" in pc_lin.companion_profile and "温柔简洁" in pc_lin.companion_profile
            conv_id = str(pc_lin.conversation.id)
            summaries = await ConversationService(db).list_conversations(owner.id, "amy")
            assert next(x for x in summaries if x["id"] == conv_id)["companion_id"] == "lin"
            with pytest.raises(HTTPException) as switch_err:
                await prepare_amy_turn(
                    user=owner,
                    dto=ChatRequest(
                        message="换角色", surface="amy", companion_id="amy",
                        conversation_id=conv_id,
                    ),
                    history_service=history, perm_service=perms, personal_service=personal,
                )
            assert switch_err.value.status_code == 409
            pc_explicit = await prepare_amy_turn(
                user=owner,
                dto=ChatRequest(
                    message="记住我们第一次去海边", surface="amy", memory_mode="auto",
                    conversation_id=conv_id,
                ),
                history_service=history, perm_service=perms, personal_service=personal,
            )
            assert pc_explicit.memory_change and pc_explicit.memory_change["changed"]
            new_item = pc_explicit.memory_change["changed"][0]
            assert new_item["space"] == "relationship:lin"
            # Invalid / unknown companion handling.
            with pytest.raises(HTTPException):
                normalize_companion_id("bad id!")
            with pytest.raises(HTTPException) as unknown:
                await get_companion(db, tenant.id, "nobody")
            assert unknown.value.status_code == 404

    _with_db(run)


def test_graph_expansion_and_vector_adapter_fallback(monkeypatch):
    from src.models import PersonalMemoryEmbedding
    from src.personal import embedding_cache, retrieval
    from src.personal.typed import normalized_text_hash

    # Deterministic graph unit: shared entity_key/evidence edges only within visible items.
    items = [
        {"id": "a", "space": "user_core", "memory_type": "decision", "entity_key": "trip.aurora",
         "text": "跨年计划去看极光", "summary": "", "title": "", "evidence": [{"source_id": "ev-1"}]},
        {"id": "b", "space": "user_core", "memory_type": "fact", "entity_key": "trip.aurora",
         "text": "玻璃屋预订完成", "summary": "", "title": "", "evidence": [{"source_id": "ev-2"}]},
        {"id": "c", "space": "user_core", "memory_type": "fact", "entity_key": "",
         "text": "完全无关的账单", "summary": "", "title": "", "evidence": [{"source_id": "ev-3"}]},
    ]
    graph = retrieval._graph_scores(items, {"a": 0.8, "b": 0.0, "c": 0.0})
    assert graph.get("b", 0.0) > 0
    assert graph.get("c", 0.0) == 0.0
    assert "a" not in graph  # seed itself is not re-added as neighbor

    async def run(factory):
        tenant, user = await _seed(factory)
        async with factory() as db:
            owner = await db.get(User, user.id)
            owner.preferences = {
                "memory": {
                    "graph_recall": True,
                    "semantic_recall": True,
                    "remote_embedding_allowed": False,
                }
            }
            await db.commit()
            projection = MemoryProjection(db)
            item1 = await projection.remember(
                tenant.id, actor="me", text="早餐喜欢吃燕麦粥", memory_type="preference",
                evidence=[{"source_kind": "message", "source_id": "vec-1", "quote": "燕麦"}],
            )
            item2 = await projection.remember(
                tenant.id, actor="me", text="晚上喜欢听爵士乐", memory_type="preference",
                evidence=[{"source_kind": "message", "source_id": "vec-2", "quote": "爵士"}],
            )
            embed_calls: list[list[str]] = []

            def fake_status():
                return {"available": True, "identity": "test:embedding:v1", "remote": False}

            def fake_embed_docs(texts):
                embed_calls.append(list(texts))
                out = []
                for text in texts:
                    out.append([0.99, 0.01] if "燕麦" in text else [0.01, 0.99])
                return out

            def fake_embed_query(text):
                return [1.0, 0.0]

            monkeypatch.setattr(embedding_cache, "embedding_status", fake_status)
            monkeypatch.setattr(embedding_cache, "_embed_documents", fake_embed_docs)
            monkeypatch.setattr(embedding_cache, "_embed_query", fake_embed_query)

            pack = await retrieval.recall_v2(
                db, tenant.id, "健康早饭", limit=2, user=owner
            )
            trace = pack["trace"]
            assert trace["adapters"][1]["status"] == "ok"
            assert trace["adapters"][2]["status"] == "ok"
            assert trace["adapters"][2]["candidates"] >= 1
            assert any("燕麦" in it["text"] for it in pack["items"])
            assert embed_calls and any("燕麦" in " ".join(batch) for batch in embed_calls)
            cached = (
                await db.execute(
                    select(PersonalMemoryEmbedding).where(
                        PersonalMemoryEmbedding.tenant_id == tenant.id
                    )
                )
            ).scalars().all()
            assert len(cached) >= 2

            # Preference off: zero embedding calls, vector trace disabled.
            owner.preferences = {"memory": {"semantic_recall": False, "graph_recall": True}}
            await db.commit()
            before_calls = len(embed_calls)
            pack_off = await retrieval.recall_v2(db, tenant.id, "健康早饭", limit=2, user=owner)
            assert pack_off["trace"]["adapters"][2]["status"] == "disabled"
            assert len(embed_calls) == before_calls

            # Remote provider without explicit consent stays disabled (no embedding call).
            owner.preferences = {
                "memory": {"semantic_recall": True, "remote_embedding_allowed": False}
            }
            await db.commit()
            monkeypatch.setattr(
                embedding_cache, "embedding_status",
                lambda: {"available": True, "identity": "remote:p:model", "remote": True},
            )
            pack_remote = await retrieval.recall_v2(db, tenant.id, "健康早饭", limit=2, user=owner)
            assert pack_remote["trace"]["adapters"][2]["status"] == "disabled"
            assert pack_remote["trace"]["adapters"][2]["reason"] == "remote_consent"
            assert len(embed_calls) == before_calls

            # Unavailable embedding binding fails open to lexical and reports unavailable.
            owner.preferences = {"memory": {"semantic_recall": True, "graph_recall": True}}
            await db.commit()
            monkeypatch.setattr(
                embedding_cache, "embedding_status",
                lambda: {"available": False, "identity": None, "remote": False},
            )
            pack_unavail = await retrieval.recall_v2(db, tenant.id, "健康早饭", limit=2, user=owner)
            assert pack_unavail["trace"]["adapters"][2]["status"] == "unavailable"
            assert pack_unavail["items"]
            # Erasure/delete cascade removes derived vector cache rows.
            await db.execute(
                delete(PersonalMemoryItem).where(PersonalMemoryItem.id == item1.id)
            )
            await db.commit()
            left = (
                await db.execute(
                    select(PersonalMemoryEmbedding).where(
                        PersonalMemoryEmbedding.item_id == item1.id
                    )
                )
            ).scalars().all()
            assert left == []
            assert item2.id  # keep reference

    _with_db(run)
