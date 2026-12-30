"""RAG 知识治理：版本、去重、异步入库任务、统一检索过滤、审阅与评测门。"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.amy.retrieval import retrieve_once
from src.build.context import ContextResolver
from src.config import postgre_addr
from src.conversation.service import _unified_retrieval_from_turn
from src.jobs.queue import claim_one
from src.models import (
    Base,
    Collection,
    Database,
    Document,
    DocumentChunk,
    KbIngestJob,
    KbReviewCandidate,
    PluginAudit,
    Role,
    Tenant,
    User,
)
from src.relation.documents import ingest_jobs
from src.relation.documents.controller import (
    DocumentMetadataIn,
    recall_test,
    resolve_kb_review,
    update_document_metadata,
)
from src.relation.documents.dedupe import (
    backfill_document_hashes,
    dedupe_chunks,
    detect_near_duplicates,
    document_duplicate_info,
)
from src.relation.documents.ingest import ingest_document_file
from src.relation.documents.service import DocumentService
from src.relation.documents.versioning import (
    DocumentFilter,
    chunk_content_hash,
    normalized_text_hash,
)
from src.retrieval.service import RetrievalService

ROOT = Path(__file__).resolve().parents[3]


def _with_db(callback):
    schema = f"test_rag_governance_{uuid.uuid4().hex[:8]}"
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


async def _seed_kb(factory):
    async with factory() as db:
        db.add_all([Role(id=1, name="user"), Role(id=3, name="admin")])
        await db.flush()
        tenant = Tenant(name=f"t-{uuid.uuid4().hex[:6]}", mode="knowledge")
        db.add(tenant)
        await db.flush()
        database = Database(name=f"db-{uuid.uuid4().hex[:6]}", tenant_id=tenant.id)
        db.add(database)
        await db.flush()
        collection = Collection(
            name=f"col-{uuid.uuid4().hex[:6]}", database_id=database.id
        )
        db.add(collection)
        await db.flush()
        admin = User(
            name=f"admin-{uuid.uuid4().hex[:6]}",
            password="x",
            role_id=3,
            is_active=True,
            token_version=0,
            tenant_id=tenant.id,
        )
        db.add(admin)
        await db.commit()
        for row in (tenant, database, collection, admin):
            await db.refresh(row)
        return SimpleNamespace(
            tenant=tenant, database=database, collection=collection, admin=admin
        )


class FakeEmbedding:
    def embed_documents(self, texts):
        return [[0.1, 0.2] for _ in texts]


class FakeMilvus:
    def __init__(self, *, fail_insert: bool = False):
        self.fail_insert = fail_insert
        self.inserted: list[dict] = []
        self.deleted: list[str] = []
        self.used: list[str] = []

    def has_collection(self, collection_name):
        return True

    def use_database(self, db_name):
        self.used.append(db_name)

    def describe_collection(self, collection_name):
        return {
            "fields": [
                {"name": name}
                for name in (
                    "doc_id",
                    "chunk_id",
                    "source_type",
                    "embedding_model",
                    "created_at",
                    "doc_group_id",
                    "doc_status",
                    "valid_from",
                    "valid_to",
                    "domain",
                    "language",
                )
            ]
        }

    def insert(self, collection_name, data):
        if self.fail_insert:
            raise RuntimeError("insert failed")
        self.inserted.extend(data)

    def flush(self, collection_name):
        return None

    def delete(self, collection_name, filter):
        self.deleted.append(filter)


def test_ingest_core_versions_dedupe_cleanup_and_review_candidates(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "src.relation.documents.ingest.inference_bindings.embedding_identity",
        lambda: "bge-m3:test",
    )

    async def run(factory):
        seed = await _seed_kb(factory)
        stored_dir = tmp_path / "docs"
        stored_dir.mkdir()
        source = stored_dir / "guide.md"
        source.write_text(
            "# 退款指南\n\n退款窗口为十四天。请保留发票与订单编号，联系支持团队处理退款。",
            encoding="utf-8",
        )
        digest = __import__("hashlib").sha256(source.read_bytes()).hexdigest()
        async with factory() as db:
            pg = DocumentService(db)
            milvus = FakeMilvus()
            doc_id = uuid.uuid4()
            out = await ingest_document_file(
                db=db,
                pg_service=pg,
                milvus=milvus,
                embedding_model=FakeEmbedding(),
                collection_id=seed.collection.id,
                collection_name=seed.collection.name,
                database_name=seed.database.name,
                user_id=seed.admin.id,
                user_name=seed.admin.name,
                tenant_id=seed.tenant.id,
                stored_path=source,
                relative_path=source.name,
                title="退款指南",
                digest=digest,
                size_bytes=source.stat().st_size,
                domain="billing",
                language="zh",
                version_label="v1",
                doc_group_id="refund-guide",
                document_id=doc_id,
                unlink_file_on_error=True,
            )
            assert out["status"] == "indexed" and out["chunk_count"] == 1
            assert out["document_status"] == "active"
            assert out["vector_fields"]["doc_status"] == "active"
            assert source.is_file()
            doc = await db.get(Document, doc_id)
            assert doc is not None and doc.domain == "billing"
            assert doc.normalized_hash == normalized_text_hash(source.read_text())
            chunk = (
                await db.execute(select(DocumentChunk).where(DocumentChunk.doc_id == doc_id))
            ).scalar_one()
            assert chunk.content_hash == chunk_content_hash(chunk.content)
            assert chunk.ordinal == 0
            assert milvus.inserted and milvus.inserted[0]["doc_status"] == "active"

            # 精确重复被拒，且暂存文件被清理
            dup_path = stored_dir / "dup.md"
            dup_path.write_bytes(source.read_bytes())
            with pytest.raises(HTTPException) as dup:
                await ingest_document_file(
                    db=db,
                    pg_service=pg,
                    milvus=milvus,
                    embedding_model=FakeEmbedding(),
                    collection_id=seed.collection.id,
                    collection_name=seed.collection.name,
                    database_name=seed.database.name,
                    user_id=seed.admin.id,
                    user_name=seed.admin.name,
                    tenant_id=seed.tenant.id,
                    stored_path=dup_path,
                    relative_path=dup_path.name,
                    title="退款指南副本",
                    digest=digest,
                    size_bytes=dup_path.stat().st_size,
                    document_id=uuid.uuid4(),
                    unlink_file_on_error=True,
                )
            assert dup.value.status_code == 409
            assert not dup_path.exists()

            # 同组新版本：旧版 superseded，保留可查
            v2_path = stored_dir / "guide-v2.md"
            v2_path.write_text(
                "# 退款指南\n\n退款窗口为十五天。请保留发票与订单编号，联系支持团队处理退款。",
                encoding="utf-8",
            )
            v2_digest = __import__("hashlib").sha256(v2_path.read_bytes()).hexdigest()
            v2_id = uuid.uuid4()
            v2 = await ingest_document_file(
                db=db,
                pg_service=pg,
                milvus=milvus,
                embedding_model=FakeEmbedding(),
                collection_id=seed.collection.id,
                collection_name=seed.collection.name,
                database_name=seed.database.name,
                user_id=seed.admin.id,
                user_name=seed.admin.name,
                tenant_id=seed.tenant.id,
                stored_path=v2_path,
                relative_path=v2_path.name,
                title="退款指南 v2",
                digest=v2_digest,
                size_bytes=v2_path.stat().st_size,
                doc_group_id="refund-guide",
                version_label="v2",
                document_id=v2_id,
                unlink_file_on_error=True,
            )
            assert v2["document_status"] == "active"
            await db.refresh(doc)
            assert doc.status == "superseded" and doc.superseded_by == str(v2_id)
            assert doc.valid_to is not None
            new_doc = await db.get(Document, v2_id)
            assert new_doc.status == "active" and new_doc.supersedes_id == str(doc_id)

            # 近似重复只生成待审阅候选，不删改原文档
            review_rows = (
                await db.execute(
                    select(KbReviewCandidate).where(
                        KbReviewCandidate.document_id == v2_id
                    )
                )
            ).scalars().all()
            assert review_rows and review_rows[0].status == "pending"
            assert review_rows[0].kind == "version_conflict"
            assert review_rows[0].matched_document_id == doc.id

            # 写入失败必须清理 PG 行、向量与文件
            fail_path = stored_dir / "fresh.md"
            fail_path.write_text("# Fresh\n\n这是一篇全新的独立文档内容。", encoding="utf-8")
            fail_digest = __import__("hashlib").sha256(fail_path.read_bytes()).hexdigest()
            failing_id = uuid.uuid4()
            with pytest.raises(RuntimeError):
                await ingest_document_file(
                    db=db,
                    pg_service=pg,
                    milvus=FakeMilvus(fail_insert=True),
                    embedding_model=FakeEmbedding(),
                    collection_id=seed.collection.id,
                    collection_name=seed.collection.name,
                    database_name=seed.database.name,
                    user_id=seed.admin.id,
                    user_name=seed.admin.name,
                    tenant_id=seed.tenant.id,
                    stored_path=fail_path,
                    relative_path=fail_path.name,
                    title="会失败的文档",
                    digest=fail_digest,
                    size_bytes=fail_path.stat().st_size,
                    document_id=failing_id,
                    unlink_file_on_error=True,
                )
            assert await db.get(Document, failing_id) is None
            assert (
                await db.execute(
                    select(DocumentChunk).where(DocumentChunk.doc_id == failing_id)
                )
            ).scalars().all() == []
            assert not fail_path.exists()

            # 旧文档哈希回填幂等
            legacy_id = uuid.uuid4()
            db.add(
                Document(
                    id=legacy_id,
                    title="legacy",
                    uploader="owner",
                    collection_id=seed.collection.id,
                )
            )
            await db.flush()
            db.add(DocumentChunk(doc_id=legacy_id, content="old chunk"))
            db.add(
                Document(
                    id=uuid.uuid4(),
                    title="legacy-empty",
                    uploader="owner",
                    collection_id=seed.collection.id,
                )
            )
            await db.commit()
            filled = await backfill_document_hashes(db)
            assert filled["documents_updated"] == 1 and filled["chunks_updated"] == 1
            assert filled["remaining"] == 0
            again = await backfill_document_hashes(db)
            assert again["documents_updated"] == 0 and again["chunks_updated"] == 0

    _with_db(run)


def test_ingest_jobs_success_retry_final_cleanup_and_cancel(monkeypatch, tmp_path):
    async def run(factory):
        seed = await _seed_kb(factory)
        monkeypatch.setattr(ingest_jobs, "doc_addr", str(tmp_path))
        source = tmp_path / "doc.md"
        source.write_text("# T\n\nbody", encoding="utf-8")
        async with factory() as db:
            job = await ingest_jobs.create_job(
                db,
                collection_id=seed.collection.id,
                user_id=seed.admin.id,
                tenant_id=seed.tenant.id,
                job_type="upload",
                payload={"database_name": "db", "collection_name": "col"},
                filename="doc.md",
                source_path=str(source),
                max_attempts=2,
            )
            claimed = await claim_one(db, KbIngestJob)
            assert claimed is not None and claimed.id == job.id
            assert claimed.status == "running" and claimed.attempts == 1

            async def fail_dispatch(*_args, **_kwargs):
                raise RuntimeError("model down")

            monkeypatch.setattr(ingest_jobs, "_dispatch_job", fail_dispatch)
            row = await ingest_jobs.process_claimed_job(
                db, claimed, embedding_model=FakeEmbedding(), milvus=FakeMilvus()
            )
            assert row.status == "pending" and row.attempts == 1
            assert row.available_at > datetime.now(timezone.utc)
            assert source.is_file()

            row.available_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            await db.commit()
            claimed2 = await claim_one(db, KbIngestJob)
            assert claimed2 is not None and claimed2.id == job.id
            row2 = await ingest_jobs.process_claimed_job(
                db, claimed2, embedding_model=FakeEmbedding(), milvus=FakeMilvus()
            )
            assert row2.status == "failed" and row2.finished_at is not None
            assert not source.exists()

            # 非重试错误立即失败
            bad_source = tmp_path / "bad.md"
            bad_source.write_text("bad", encoding="utf-8")
            bad_job = await ingest_jobs.create_job(
                db,
                collection_id=seed.collection.id,
                user_id=seed.admin.id,
                tenant_id=seed.tenant.id,
                job_type="upload",
                payload={},
                filename="bad.md",
                source_path=str(bad_source),
                max_attempts=3,
            )
            claimed_bad = await claim_one(db, KbIngestJob)
            assert claimed_bad.id == bad_job.id

            async def reject(*_args, **_kwargs):
                raise HTTPException(status_code=409, detail="duplicate")

            monkeypatch.setattr(ingest_jobs, "_dispatch_job", reject)
            failed_bad = await ingest_jobs.process_claimed_job(
                db, claimed_bad, embedding_model=FakeEmbedding(), milvus=FakeMilvus()
            )
            assert failed_bad.status == "failed"
            assert "duplicate" in (failed_bad.last_error or "")
            assert not bad_source.exists()

            # 取消/重试幂等：upload 取消清理暂存文件后不可重试；running 任务不可取消
            cancel_source = tmp_path / "cancel.md"
            cancel_source.write_text("cancel", encoding="utf-8")
            pending = await ingest_jobs.create_job(
                db,
                collection_id=seed.collection.id,
                user_id=seed.admin.id,
                tenant_id=seed.tenant.id,
                job_type="upload",
                payload={},
                filename="cancel.md",
                source_path=str(cancel_source),
            )
            cancelled = await ingest_jobs.cancel_job(db, pending)
            assert cancelled.status == "cancelled" and not cancel_source.exists()
            assert ingest_jobs.job_dict(cancelled)["can_retry"] is False
            assert (await ingest_jobs.cancel_job(db, cancelled)).status == "cancelled"
            with pytest.raises(HTTPException) as retry_missing:
                await ingest_jobs.retry_job(db, cancelled)
            assert retry_missing.value.status_code == 409

            running_job = await ingest_jobs.create_job(
                db,
                collection_id=seed.collection.id,
                user_id=seed.admin.id,
                tenant_id=seed.tenant.id,
                job_type="upload",
                payload={},
                filename="running.md",
            )
            claimed_running = await claim_one(db, KbIngestJob)
            assert claimed_running.id == running_job.id
            with pytest.raises(HTTPException) as cannot_cancel:
                await ingest_jobs.cancel_job(db, claimed_running)
            assert cannot_cancel.value.status_code == 409

            # 非 upload 任务取消后仍可重试
            rebuild_job = await ingest_jobs.create_job(
                db,
                collection_id=seed.collection.id,
                user_id=seed.admin.id,
                tenant_id=seed.tenant.id,
                job_type="rebuild_collection",
                payload={"database_name": "db", "collection_name": "col"},
            )
            cancelled_rebuild = await ingest_jobs.cancel_job(db, rebuild_job)
            assert ingest_jobs.job_dict(cancelled_rebuild)["can_retry"] is True
            retried = await ingest_jobs.retry_job(db, cancelled_rebuild)
            assert retried.status == "pending" and retried.attempts == 0
            retried.status = "failed"
            await db.commit()

            # 成功完成
            async def ok_dispatch(*_args, **_kwargs):
                return {"document_id": "doc-ok", "chunk_count": 1}

            monkeypatch.setattr(ingest_jobs, "_dispatch_job", ok_dispatch)
            pending2 = await ingest_jobs.create_job(
                db,
                collection_id=seed.collection.id,
                user_id=seed.admin.id,
                tenant_id=seed.tenant.id,
                job_type="upload",
                payload={},
                filename="ok.md",
            )
            claimed_ok = await claim_one(db, KbIngestJob)
            assert claimed_ok.id == pending2.id
            done = await ingest_jobs.process_claimed_job(
                db, claimed_ok, embedding_model=FakeEmbedding(), milvus=FakeMilvus()
            )
            assert done.status == "done" and done.result["document_id"] == "doc-ok"

    _with_db(run)


def test_ingest_job_dispatch_upload_wires_shared_core(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "src.relation.documents.ingest.inference_bindings.embedding_identity",
        lambda: "bge-m3:test",
    )

    async def run(factory):
        seed = await _seed_kb(factory)
        stored = tmp_path / "queued.md"
        stored.write_text("# Queued\n\nqueue upload body", encoding="utf-8")
        digest = __import__("hashlib").sha256(stored.read_bytes()).hexdigest()
        doc_id = uuid.uuid4()
        async with factory() as db:
            job = await ingest_jobs.create_job(
                db,
                collection_id=seed.collection.id,
                user_id=seed.admin.id,
                tenant_id=seed.tenant.id,
                job_type="upload",
                payload={
                    "database_name": seed.database.name,
                    "collection_name": seed.collection.name,
                    "document_id": str(doc_id),
                    "relative_path": stored.name,
                    "sha256": digest,
                    "size_bytes": stored.stat().st_size,
                    "uploader": seed.admin.name,
                    "doc_group_id": "queued-group",
                    "version_label": "v1",
                },
                filename="queued.md",
                source_path=str(stored),
                document_id=doc_id,
            )
            claimed = await claim_one(db, KbIngestJob)
            assert claimed.id == job.id
            milvus = FakeMilvus()
            done = await ingest_jobs.process_claimed_job(
                db, claimed, embedding_model=FakeEmbedding(), milvus=milvus
            )
            assert done.status == "done" and done.result["document_id"] == str(doc_id)
            assert await db.get(Document, doc_id) is not None
            assert milvus.inserted

    _with_db(run)


class _FakeVector:
    def __init__(self, hits):
        self.hits = hits

    async def document_query_service(self, **kwargs):
        return self.hits

    async def documents_query_multi_service(self, **kwargs):
        return self.hits


class _FakeLLM:
    def __init__(self, db, *, fail_rerank=False):
        self.db = db
        self.fail_rerank = fail_rerank
        self.relation_docs = DocumentService(db)

    async def hydrate_texts(self, ranked, limit=10, document_filter=None):
        chunks = await self.relation_docs.chunk_get_many_service(
            [(r.get("doc_id"), r.get("chunk_id")) for r in ranked],
            document_filter=document_filter,
        )
        by_key = {(str(c.doc_id), int(c.id)): c for c in chunks}
        out = []
        for item in ranked:
            chunk = by_key.get((str(item.get("doc_id")), int(item.get("chunk_id"))))
            if chunk is None:
                continue
            out.append(
                {
                    **item,
                    "text": chunk.content,
                    "section_path": chunk.section_path,
                    "ordinal": chunk.ordinal,
                }
            )
        return out[:limit]

    async def rerank_items(self, query, items):
        if self.fail_rerank:
            raise RuntimeError("rerank down")
        return sorted(items, key=lambda item: item.get("distance") or 0)[:5]


def test_unified_retrieval_default_active_filter_history_and_rerank_degrade():
    async def run(factory):
        seed = await _seed_kb(factory)
        async with factory() as db:
            now = datetime.now(timezone.utc)
            active = Document(
                id=uuid.uuid4(),
                title="Active Guide",
                uploader="owner",
                collection_id=seed.collection.id,
                status="active",
                version_label="v2",
                domain="engineering",
                language="zh",
                doc_group_id="guide",
                normalized_hash="h-active",
            )
            old = Document(
                id=uuid.uuid4(),
                title="Old Guide",
                uploader="owner",
                collection_id=seed.collection.id,
                status="superseded",
                version_label="v1",
                doc_group_id="guide",
                normalized_hash="h-old",
                valid_to=now,
            )
            expired = Document(
                id=uuid.uuid4(),
                title="Expired Guide",
                uploader="owner",
                collection_id=seed.collection.id,
                status="active",
                version_label="v3",
                valid_to=now - timedelta(days=1),
                normalized_hash="h-expired",
            )
            db.add_all([active, old, expired])
            await db.flush()
            chunks = [
                DocumentChunk(
                    id=9101,
                    doc_id=active.id,
                    content="ERR_QUOTA_EXCEEDED 时检查代理配置并直连本地服务",
                    enabled=True,
                    section_path="运维 > 代理",
                    ordinal=0,
                    content_hash="c-active",
                ),
                DocumentChunk(
                    id=9102,
                    doc_id=old.id,
                    content="ERR_QUOTA_EXCEEDED 旧版代理配置说明",
                    enabled=True,
                    section_path="旧版",
                    ordinal=0,
                    content_hash="c-old",
                ),
                DocumentChunk(
                    id=9103,
                    doc_id=expired.id,
                    content="ERR_QUOTA_EXCEEDED 过期版本配置",
                    enabled=True,
                    content_hash="c-expired",
                ),
            ]
            db.add_all(chunks)
            await db.commit()

            hits = [
                {"entity": {"doc_id": str(active.id), "chunk_id": 9101}, "distance": 0.1},
                {"entity": {"doc_id": str(old.id), "chunk_id": 9102}, "distance": 0.2},
                {"entity": {"doc_id": str(expired.id), "chunk_id": 9103}, "distance": 0.3},
            ]
            relation_docs = DocumentService(db)
            citations, texts, trace, degraded = await retrieve_once(
                llm_service=_FakeLLM(db),
                document_service=_FakeVector(hits),
                relation_db=db,
                relation_docs=relation_docs,
                query="ERR_QUOTA_EXCEEDED",
                sources=[
                    {
                        "database_name": seed.database.name,
                        "collection_name": seed.collection.name,
                    }
                ],
                rerank=True,
            )
            assert degraded is None
            assert [c["document_id"] for c in citations] == [str(active.id)]
            assert citations[0]["version_label"] == "v2"
            assert citations[0]["status"] == "active"
            assert citations[0]["section_path"] == "运维 > 代理"
            assert citations[0]["locator"]["section_path"] == "运维 > 代理"
            assert trace["filter"]["status"] == "active"
            assert trace["vector_candidates"] == 3 and trace["lexical_candidates"] == 1
            assert trace["rerank"] is True and trace["top_k"] == 10
            assert texts and "代理配置" in texts[0]

            # 显式历史查询：只返回 superseded 版本
            old_citations, _texts, old_trace, _ = await retrieve_once(
                llm_service=_FakeLLM(db),
                document_service=_FakeVector(hits),
                relation_db=db,
                relation_docs=relation_docs,
                query="ERR_QUOTA_EXCEEDED",
                sources=[
                    {
                        "database_name": seed.database.name,
                        "collection_name": seed.collection.name,
                    }
                ],
                document_filter=DocumentFilter(status="superseded"),
                rerank=True,
            )
            assert [c["document_id"] for c in old_citations] == [str(old.id)]
            assert old_citations[0]["status"] == "superseded"
            assert old_trace["filter"]["status"] == "superseded"

            # 时间点历史查询：as_of 时旧版还在有效期内，应返回 active+superseded
            hist_citations, _ht, hist_trace, _hd = await retrieve_once(
                llm_service=_FakeLLM(db),
                document_service=_FakeVector(hits),
                relation_db=db,
                relation_docs=relation_docs,
                query="ERR_QUOTA_EXCEEDED",
                sources=[
                    {
                        "database_name": seed.database.name,
                        "collection_name": seed.collection.name,
                    }
                ],
                document_filter=DocumentFilter(
                    status="active", as_of=now - timedelta(hours=1)
                ),
                rerank=True,
            )
            assert {c["document_id"] for c in hist_citations} == {
                str(active.id),
                str(old.id),
            }
            assert hist_trace["filter"]["as_of"]

            # rerank 不可用：显式降级，仍返回按融合顺序的证据
            degraded_citations, _t, deg_trace, deg = await retrieve_once(
                llm_service=_FakeLLM(db, fail_rerank=True),
                document_service=_FakeVector(hits),
                relation_db=db,
                relation_docs=relation_docs,
                query="ERR_QUOTA_EXCEEDED",
                sources=[
                    {
                        "database_name": seed.database.name,
                        "collection_name": seed.collection.name,
                    }
                ],
                rerank=True,
            )
            assert deg == "rerank_unavailable"
            assert deg_trace["degraded"] == "rerank_unavailable"
            assert [c["document_id"] for c in degraded_citations] == [str(active.id)]

            # RetrievalService 单一入口也默认 active
            service = RetrievalService(
                llm_service=_FakeLLM(db),
                document_service=_FakeVector(hits),
                relation_db=db,
                relation_docs=relation_docs,
            )
            result = await service.retrieve(
                query="ERR_QUOTA_EXCEEDED",
                sources=[
                    {
                        "database_name": seed.database.name,
                        "collection_name": seed.collection.name,
                    }
                ],
                rerank=False,
            )
            assert result.mode == "vector"
            assert [c["document_id"] for c in result.citations] == [str(active.id)]
            assert result.results()[0]["version_label"] == "v2"

            # ContextResolver 默认拒绝历史/失效文档，生效版本带版本标注
            resolver = ContextResolver(db)

            async def allow(*_args, **_kwargs):
                return True

            resolver.permissions.can_access_document = allow
            resolver.permissions.can_access_chunk = allow
            label, body, _digest = await resolver._resolve_kb_document(
                seed.admin, {"document_id": str(active.id)}
            )
            assert label == "文档 Active Guide" and "版本 v2" in body
            with pytest.raises(HTTPException) as denied:
                await resolver._resolve_kb_document(
                    seed.admin, {"document_id": str(old.id)}
                )
            assert denied.value.status_code == 403

    _with_db(run)


def test_review_resolution_is_idempotent_and_audited(monkeypatch):
    async def run(factory):
        seed = await _seed_kb(factory)
        async with factory() as db:
            old = Document(
                id=uuid.uuid4(),
                title="旧说明",
                uploader="owner",
                collection_id=seed.collection.id,
                status="active",
                doc_group_id="g1",
                version_label="v1",
            )
            new = Document(
                id=uuid.uuid4(),
                title="新说明",
                uploader="owner",
                collection_id=seed.collection.id,
                status="draft",
                doc_group_id="g1",
                version_label="v2",
            )
            db.add_all([old, new])
            await db.flush()
            review = KbReviewCandidate(
                id=uuid.uuid4().hex[:32],
                tenant_id=seed.tenant.id,
                user_id=seed.admin.id,
                collection_id=seed.collection.id,
                document_id=new.id,
                matched_document_id=old.id,
                kind="version_conflict",
                score=0.91,
                status="pending",
                detail={},
            )
            db.add(review)
            await db.commit()

            class _Perm:
                async def require_write_document(self, *_args, **_kwargs):
                    return None

                async def _document_info(self, *_args, **_kwargs):
                    return None

            class _Pg:
                relation_db = db

            body = SimpleNamespace(action="supersede", note="新版生效")
            out = await resolve_kb_review(
                review_id=review.id,
                body=body,
                current_user=seed.admin,
                perm_service=_Perm(),
                pg_service=_Pg(),
            )
            assert out["status"] == "superseded"
            await db.refresh(old)
            await db.refresh(new)
            assert old.status == "superseded" and old.superseded_by == str(new.id)
            assert new.status == "active" and new.supersedes_id == str(old.id)
            assert new.doc_group_id == "g1"
            repeated = await resolve_kb_review(
                review_id=review.id,
                body=body,
                current_user=seed.admin,
                perm_service=_Perm(),
                pg_service=_Pg(),
            )
            assert repeated["status"] == "superseded"
            with pytest.raises(HTTPException) as conflict:
                await resolve_kb_review(
                    review_id=review.id,
                    body=SimpleNamespace(action="ignore", note=None),
                    current_user=seed.admin,
                    perm_service=_Perm(),
                    pg_service=_Pg(),
                )
            assert conflict.value.status_code == 409
            audits = (
                await db.execute(
                    select(PluginAudit).where(PluginAudit.profile == "kb-review")
                )
            ).scalars().all()
            assert len(audits) == 1

    _with_db(run)


def test_unified_turn_retrieval_mapping_for_quality_queue():
    mapped = _unified_retrieval_from_turn(
        {
            "turn": {
                "scope": {
                    "mode": "auto",
                    "source_count": 1,
                    "sources": [{"database_name": "game", "collection_name": "test"}],
                },
                "citations": [
                    {
                        "document_id": "d1",
                        "title": "Guide",
                        "relevance_score": 0.81,
                        "version_label": "v2",
                        "status": "active",
                    }
                ],
                "retrieval_trace_summary": {
                    "queries": ["q"],
                    "rounds": 1,
                    "candidates": 4,
                    "returned": 1,
                    "elapsed_ms": 12,
                    "rerank": True,
                    "degraded": "rerank_unavailable",
                    "filter": {"status": "active"},
                },
            }
        }
    )
    assert mapped["outcome"] == "ok"
    assert mapped["reranked"] is False
    assert mapped["degraded"] == "rerank_unavailable"
    assert mapped["filter"]["status"] == "active"
    assert mapped["versions"][0]["version_label"] == "v2"
    assert mapped["score_max"] == 0.81
    empty = _unified_retrieval_from_turn(
        {
            "turn": {
                "citations": [],
                "retrieval_trace_summary": {
                    "candidates": 0,
                    "returned": 0,
                    "elapsed_ms": 1,
                },
            }
        }
    )
    assert empty["outcome"] == "no_hits"
    filtered = _unified_retrieval_from_turn(
        {
            "turn": {
                "citations": [],
                "retrieval_trace_summary": {
                    "candidates": 3,
                    "returned": 0,
                    "elapsed_ms": 1,
                },
            }
        }
    )
    assert filtered["outcome"] == "filtered_out"


def test_rag_eval_metrics_and_threshold_gate():
    path = ROOT / "scripts" / "rag_eval.py"
    spec = importlib.util.spec_from_file_location("rag_eval_script", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    rows = module.load_golden(ROOT / "apps" / "backend" / "tests" / "fixtures" / "rag_golden.jsonl")
    assert len(rows) >= 6
    assert {row["category"] for row in rows} >= {
        "game_fact",
        "synthesis",
        "unanswerable",
        "old_version",
        "duplicate",
        "conflict",
    }

    class Args:
        min_hit = 0.6
        min_mrr = 0.4
        min_citation_accuracy = 0.6
        max_unsupported = 0.25
        max_old_version_error = 0.0

    report = module.self_test(rows, Args())
    assert report["passed"] is True
    assert report["metrics"]["old_version_error_rate"] == 0.0
    assert report["metrics"]["unsupported_answer_rate"] == 0.0

    # 旧版本混入 → 评测门必须失败
    def bad_retrieval(row):
        if row.get("unanswerable"):
            return {"citations": [{"title": "x", "status": "active"}], "elapsed_ms": 1}
        return {
            "citations": [
                {
                    "title": (row.get("expected_titles") or ["x"])[0],
                    "version_label": "v1.0" if row.get("category") == "old_version" else row.get("expected_version_label"),
                    "status": "superseded" if row.get("category") == "old_version" else "active",
                    "relevance_score": 0.5,
                }
            ],
            "elapsed_ms": 1,
        }

    bad = module.build_report(rows, bad_retrieval, Args())
    assert bad["passed"] is False
    assert bad["metrics"]["old_version_error_rate"] > 0
    assert bad["metrics"]["unsupported_answer_rate"] > 0

def test_batch_upload_jobs_reports_per_file_errors_without_stopping(monkeypatch, tmp_path):
    from io import BytesIO

    from starlette.datastructures import UploadFile

    from src.relation.documents import controller as docs_ctl

    monkeypatch.setattr(docs_ctl, "doc_addr", str(tmp_path))
    monkeypatch.setattr(ingest_jobs, "doc_addr", str(tmp_path))

    async def run(factory):
        seed = await _seed_kb(factory)
        async with factory() as db:
            class _CollectionSvc:
                async def collection_get_service(self, name):
                    return SimpleNamespace(id=seed.collection.id, name=name)

                async def collection_database_name_service(self, name):
                    return seed.database.name

            class _Perm:
                async def require_write_collection(self, *_args, **_kwargs):
                    return None

            good = UploadFile(file=BytesIO("# Batch\n\nnew batch content".encode()), filename="good.md")
            bad = UploadFile(file=BytesIO(b"nope"), filename="bad.exe")
            result = await docs_ctl.create_batch_upload_jobs(
                collection_name=seed.collection.name,
                database_name=seed.database.name,
                files=[good, bad],
                doc_group_id=None,
                version_label=None,
                valid_from=None,
                valid_to=None,
                source_url=None,
                language=None,
                domain=None,
                tags=None,
                current_user=seed.admin,
                perm_service=_Perm(),
                pg_service=DocumentService(db),
                collection_service=_CollectionSvc(),
            )
            assert len(result["jobs"]) == 1 and result["jobs"][0]["filename"] == "good.md"
            assert result["jobs"][0]["status"] == "pending"
            assert result["batch_id"]
            assert len(result["errors"]) == 1
            assert result["errors"][0]["filename"] == "bad.exe"
            assert result["errors"][0]["status"] == 415
            job = await db.get(KbIngestJob, result["jobs"][0]["id"])
            assert job is not None and Path(job.source_path).is_file()
            assert job.payload["batch_id"] == result["batch_id"]
            await docs_ctl.cancel_kb_job(
                result["jobs"][0]["id"],
                current_user=seed.admin,
                perm_service=_Perm(),
                pg_service=DocumentService(db),
            )
            await db.refresh(job)
            assert job.status == "cancelled" and not Path(job.source_path).exists()

    _with_db(run)


def test_rebuild_collection_writes_schema_v2_fields(monkeypatch):
    from src.vector.documents import rebuild as rebuild_mod
    from src.vector.documents.metadata import VECTOR_METADATA_FIELDS

    monkeypatch.setattr(
        "src.vector.documents.rebuild.inference_bindings.embedding_identity",
        lambda: "bge-m3:test",
    )

    async def run(factory):
        seed = await _seed_kb(factory)
        async with factory() as db:
            doc = Document(
                id=uuid.uuid4(),
                title="Rebuild Guide",
                uploader="owner",
                collection_id=seed.collection.id,
                status="active",
                version_label="v2",
                doc_group_id="rebuild-group",
                domain="engineering",
                language="zh",
                meta={"sha256": "abc"},
            )
            db.add(doc)
            await db.flush()
            db.add(
                DocumentChunk(
                    doc_id=doc.id,
                    content="rebuild chunk text",
                    enabled=True,
                    content_hash="h1",
                )
            )
            await db.commit()

            class _Milvus:
                def __init__(self):
                    self.dropped = []
                    self.inserted = []
                    self.used = []

                def use_database(self, db_name):
                    self.used.append(db_name)

                def has_collection(self, collection_name):
                    return True

                def drop_collection(self, collection_name):
                    self.dropped.append(collection_name)

                def insert(self, collection_name, data):
                    self.inserted.extend(data)

                def flush(self, collection_name):
                    return None

            async def fake_create(self, collection_name, database_name, description):
                return {}

            monkeypatch.setattr(
                rebuild_mod.CollectionService, "collection_create_service", fake_create
            )
            milvus = _Milvus()
            out = await rebuild_mod.rebuild_collection(
                db,
                database_name=seed.database.name,
                collection_name=seed.collection.name,
                milvus=milvus,
                embedding_model=FakeEmbedding(),
                confirm=True,
            )
            assert out["schema"] == "v2" and out["chunks"] == 1
            assert milvus.dropped == [seed.collection.name]
            item = milvus.inserted[0]
            for field in VECTOR_METADATA_FIELDS:
                assert field in item, field
            assert item["doc_status"] == "active"
            assert item["doc_group_id"] == "rebuild-group"
            assert item["domain"] == "engineering"
            assert item["language"] == "zh"
            with pytest.raises(HTTPException) as no_confirm:
                await rebuild_mod.rebuild_collection(
                    db,
                    database_name=seed.database.name,
                    collection_name=seed.collection.name,
                    milvus=milvus,
                    embedding_model=FakeEmbedding(),
                    confirm=False,
                )
            assert no_confirm.value.status_code == 422

    _with_db(run)

def test_metadata_active_audits_activation_and_chunk_edit_updates_hash_and_delete_cleans_reviews():
    async def run(factory):
        seed = await _seed_kb(factory)
        async with factory() as db:
            old = Document(
                id=uuid.uuid4(),
                title="Old Active",
                uploader="owner",
                collection_id=seed.collection.id,
                status="active",
                doc_group_id="meta-group",
                version_label="v1",
            )
            draft = Document(
                id=uuid.uuid4(),
                title="New Draft",
                uploader="owner",
                collection_id=seed.collection.id,
                status="draft",
                doc_group_id="meta-group",
                version_label="v2",
            )
            db.add_all([old, draft])
            await db.flush()
            db.add(DocumentChunk(doc_id=draft.id, content="old chunk body"))
            review = KbReviewCandidate(
                id=uuid.uuid4().hex[:32],
                tenant_id=seed.tenant.id,
                user_id=seed.admin.id,
                collection_id=seed.collection.id,
                document_id=draft.id,
                matched_document_id=old.id,
                kind="version_conflict",
                status="pending",
                detail={},
            )
            db.add(review)
            await db.commit()

            class _Perm:
                async def require_write_document(self, *_args, **_kwargs):
                    return None

                async def can_access_document(self, *_args, **_kwargs):
                    return True

                async def _document_info(self, *_args, **_kwargs):
                    return None

            class _Pg:
                def __init__(self):
                    self.relation_db = db

            pg_service = DocumentService(db)
            out = await update_document_metadata(
                document_id=draft.id,
                body=DocumentMetadataIn(status="active"),
                current_user=seed.admin,
                perm_service=_Perm(),
                pg_service=pg_service,
            )
            assert out["status"] == "active"
            await db.refresh(old)
            await db.refresh(draft)
            assert old.status == "superseded" and old.superseded_by == str(draft.id)
            assert draft.status == "active"

            # 编辑分块正文必须同步更新 content_hash
            chunk = (
                await db.execute(
                    select(DocumentChunk).where(DocumentChunk.doc_id == draft.id)
                )
            ).scalar_one()
            await pg_service.chunk_touch_service(draft.id, "new chunk body", chunk.id)
            await db.refresh(chunk)
            assert chunk.content == "new chunk body"
            assert chunk.content_hash == chunk_content_hash("new chunk body")

            # 删除文档时清理其审阅候选，避免管理台出现悬空行
            await pg_service.document_delete_service(draft.id, None)
            assert await db.get(KbReviewCandidate, review.id) is None

    _with_db(run)

def test_recall_top_k_caps_returned_and_results():
    async def run(factory):
        seed = await _seed_kb(factory)
        async with factory() as db:
            docs = []
            chunks = []
            for idx in range(3):
                doc = Document(
                    id=uuid.uuid4(),
                    title=f"Recall {idx}",
                    uploader="owner",
                    collection_id=seed.collection.id,
                    status="active",
                    version_label=f"v{idx}",
                    normalized_hash=f"h-{idx}",
                )
                db.add(doc)
                await db.flush()
                chunk = DocumentChunk(
                    id=9200 + idx,
                    doc_id=doc.id,
                    content=f"recall token body {idx}",
                    enabled=True,
                    content_hash=f"c-{idx}",
                )
                db.add(chunk)
                docs.append(doc)
                chunks.append(chunk)
            await db.commit()
            hits = [
                {"entity": {"doc_id": str(d.id), "chunk_id": c.id}, "distance": 0.1 + i}
                for i, (d, c) in enumerate(zip(docs, chunks))
            ]

            class _Perm:
                async def require_read_source(self, *_args, **_kwargs):
                    return None

                async def chunk_filter_for_source(self, *_args, **_kwargs):
                    return None

                async def filter_chunk_hits(self, _user_id, hits, **_kwargs):
                    return hits

            out = await recall_test(
                collection_name=seed.collection.name,
                database_name=seed.database.name,
                query="recall token",
                top_k=2,
                rerank=False,
                status=None,
                domain=None,
                language=None,
                as_of=None,
                deep=False,
                current_user=seed.admin,
                perm_service=_Perm(),
                document_service=DocumentService(db),
                vector_document_service=_FakeVector(hits),
                llm_service=_FakeLLM(db),
            )
            assert out["returned"] == 2
            assert len(out["results"]) == 2
            assert out["candidate_count"] >= 2
            assert out["trace"]["filter"]["status"] == "active"

    _with_db(run)

def test_document_active_group_unique_constraint_and_build_fingerprint():
    from sqlalchemy.exc import IntegrityError

    from src.system.controller import backend_build
    from src.version import build_info

    info = build_info()
    assert info["version"] and info["fingerprint"] and info["started_at"]
    assert asyncio.run(backend_build()) == info

    async def run(factory):
        seed = await _seed_kb(factory)
        async with factory() as db:
            first = Document(
                id=uuid.uuid4(),
                title="active one",
                uploader="owner",
                collection_id=seed.collection.id,
                status="active",
                doc_group_id="unique-group",
                version_label="v1",
            )
            db.add(first)
            await db.commit()
            db.add(
                Document(
                    id=uuid.uuid4(),
                    title="active two",
                    uploader="owner",
                    collection_id=seed.collection.id,
                    status="active",
                    doc_group_id="unique-group",
                    version_label="v2",
                )
            )
            with pytest.raises(IntegrityError):
                await db.commit()
            await db.rollback()
            # 旧文档无 doc_group_id 不受约束，可共存
            db.add_all(
                [
                    Document(
                        id=uuid.uuid4(),
                        title="legacy one",
                        uploader="owner",
                        collection_id=seed.collection.id,
                        status="active",
                    ),
                    Document(
                        id=uuid.uuid4(),
                        title="legacy two",
                        uploader="owner",
                        collection_id=seed.collection.id,
                        status="active",
                    ),
                ]
            )
            await db.commit()

    _with_db(run)
