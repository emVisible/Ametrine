#!/usr/bin/env python3
"""RAG golden 评测门：检索命中/MRR/引用正确率/无据证据率/旧版本误答与延迟。

默认对当前 Ametrine 知识库跑固定 golden set（需 PG/Milvus/embedding 就绪）：
    apps/backend/.venv/bin/python scripts/rag_eval.py \
        --golden apps/backend/tests/fixtures/rag_golden.jsonl \
        --database game --collection test --json-out /tmp/rag-eval.json

可复现的自包含基线（在目标库建临时隔离集合、导入固定 golden 语料、评测后自动清理）：
    apps/backend/.venv/bin/python scripts/rag_eval.py --seed --database game \
        --json-out docs/compat/rag_eval_baseline.json

离线自检（不连库，验证指标与阈值门逻辑）：
    apps/backend/.venv/bin/python scripts/rag_eval.py --self-test

退出码：0 通过阈值；1 指标未过阈值；2 参数/环境错误。
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import shutil
import sys
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "apps" / "backend"
sys.path.insert(0, str(BACKEND))
DEFAULT_GOLDEN = BACKEND / "tests" / "fixtures" / "rag_golden.jsonl"
DEFAULT_CORPUS = BACKEND / "tests" / "fixtures" / "rag_golden_corpus.json"


def _norm(text: Any) -> str:
    return " ".join(str(text or "").lower().split())


def _title_match(citation: dict[str, Any], titles: list[str]) -> bool:
    title = _norm(citation.get("title"))
    return any(title == _norm(t) or _norm(t) in title for t in titles if t)


def load_golden(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as fh:
        for line_no, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{line_no} JSON 不合法：{exc}") from exc
            if not row.get("id") or not row.get("query"):
                raise ValueError(f"{path}:{line_no} 缺少 id/query")
            rows.append(row)
    if not rows:
        raise ValueError(f"{path} 为空")
    return rows


@dataclass
class CaseResult:
    id: str
    category: str
    hit: bool
    mrr: float
    citation_correct: bool
    unsupported: bool
    old_version_error: bool
    latency_ms: float
    returned: int
    citations: list[dict[str, Any]]
    degraded: str | None = None
    error: str | None = None


def evaluate_case(row: dict[str, Any], retrieval: dict[str, Any]) -> CaseResult:
    """纯函数：把一次检索结果与 golden 期望比对出可复现指标。"""
    citations = list(retrieval.get("citations") or [])
    expected = list(row.get("expected_titles") or [])
    unanswerable = bool(row.get("unanswerable"))
    rank = 0
    for idx, citation in enumerate(citations[: int(row.get("top_k") or 10)], 1):
        if unanswerable:
            break
        if not _title_match(citation, expected):
            continue
        expected_version = row.get("expected_version_label")
        if expected_version and citation.get("version_label") != expected_version:
            continue
        rank = idx
        break
    hit = bool(rank) if not unanswerable else False
    mrr = (1.0 / rank) if rank else 0.0
    if unanswerable:
        # 无答案问题若仍返回检索证据，视为「可能被当成有据可答」的无据证据率
        unsupported = bool(citations)
        citation_correct = not citations
    else:
        unsupported = False
        relevant = [
            c
            for c in citations
            if _title_match(c, expected)
            and (
                not row.get("expected_version_label")
                or c.get("version_label") == row.get("expected_version_label")
            )
        ]
        citation_correct = bool(relevant) if expected else True
    old_version_error = False
    forbidden_versions = set(row.get("forbidden_versions") or [])
    forbidden_titles = list(row.get("forbidden_titles") or []) + list(row.get("excluded_titles") or [])
    if row.get("old_version_should_not_appear") or forbidden_versions or forbidden_titles:
        for citation in citations:
            # 版本号只在对应文档语义下比较：不同文档都可能使用 v1.0 这样的版本标签
            version_scope_match = (not expected) or _title_match(citation, expected)
            if citation.get("version_label") in forbidden_versions and version_scope_match:
                old_version_error = True
            if citation.get("status") not in (None, "active"):
                old_version_error = True
            if _title_match(citation, forbidden_titles):
                old_version_error = True
    return CaseResult(
        id=str(row["id"]),
        category=str(row.get("category") or "general"),
        hit=hit,
        mrr=mrr,
        citation_correct=citation_correct,
        unsupported=unsupported,
        old_version_error=old_version_error,
        latency_ms=float(retrieval.get("elapsed_ms") or 0.0),
        returned=len(citations),
        citations=citations,
        degraded=retrieval.get("degraded"),
        error=retrieval.get("error"),
    )


def aggregate(results: list[CaseResult]) -> dict[str, Any]:
    total = len(results) or 1
    hit_at_k = sum(1 for r in results if r.hit) / total
    mrr = sum(r.mrr for r in results) / total
    citation_accuracy = sum(1 for r in results if r.citation_correct) / total
    unsupported_rate = sum(1 for r in results if r.unsupported) / total
    old_version_error_rate = sum(1 for r in results if r.old_version_error) / total
    latencies = sorted(r.latency_ms for r in results)
    p95 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))] if latencies else 0.0
    return {
        "queries": len(results),
        "hit_at_k": round(hit_at_k, 4),
        "mrr": round(mrr, 4),
        "citation_accuracy": round(citation_accuracy, 4),
        "unsupported_answer_rate": round(unsupported_rate, 4),
        "old_version_error_rate": round(old_version_error_rate, 4),
        "avg_latency_ms": round(sum(latencies) / total, 2),
        "p95_latency_ms": round(p95, 2),
    }


def threshold_problems(metrics: dict[str, Any], args) -> list[str]:
    problems: list[str] = []
    if metrics["hit_at_k"] < args.min_hit:
        problems.append(f"hit_at_k {metrics['hit_at_k']} < {args.min_hit}")
    if metrics["mrr"] < args.min_mrr:
        problems.append(f"mrr {metrics['mrr']} < {args.min_mrr}")
    if metrics["citation_accuracy"] < args.min_citation_accuracy:
        problems.append(
            f"citation_accuracy {metrics['citation_accuracy']} < {args.min_citation_accuracy}"
        )
    if metrics["unsupported_answer_rate"] > args.max_unsupported:
        problems.append(
            f"unsupported_answer_rate {metrics['unsupported_answer_rate']} > {args.max_unsupported}"
        )
    if metrics["old_version_error_rate"] > args.max_old_version_error:
        problems.append(
            f"old_version_error_rate {metrics['old_version_error_rate']} > {args.max_old_version_error}"
        )
    return problems


def build_report(
    rows: list[dict[str, Any]],
    retrieval_fn: Callable[[dict[str, Any]], dict[str, Any]],
    args,
) -> dict[str, Any]:
    results = []
    for row in rows:
        try:
            retrieval = retrieval_fn(row) or {}
        except Exception as exc:  # noqa: BLE001 单条失败要计入并保持退出码可判断
            retrieval = {"citations": [], "elapsed_ms": 0, "error": f"{type(exc).__name__}: {exc}"}
        results.append(evaluate_case(row, retrieval))
    metrics = aggregate(results)
    problems = threshold_problems(metrics, args)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "golden_count": len(rows),
        "metrics": metrics,
        "thresholds": {
            "min_hit": args.min_hit,
            "min_mrr": args.min_mrr,
            "min_citation_accuracy": args.min_citation_accuracy,
            "max_unsupported": args.max_unsupported,
            "max_old_version_error": args.max_old_version_error,
        },
        "passed": not problems,
        "problems": problems,
        "cases": [
            {
                **r.__dict__,
                "citations": [
                    {
                        key: c.get(key)
                        for key in (
                            "title",
                            "version_label",
                            "status",
                            "relevance_score",
                            "document_id",
                            "chunk_id",
                        )
                    }
                    for c in r.citations
                ],
            }
            for r in results
        ],
    }


def load_corpus(path: Path) -> list[dict[str, Any]]:
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"{path} 不是非空的语料数组")
    for item in rows:
        for key in ("id", "title", "doc_group_id", "version_label", "status", "content"):
            if not item.get(key):
                raise ValueError(f"{path} 语料缺少字段：{key}")
    return rows


async def _run_retrieval(
    rows: list[dict[str, Any]], args, collection_name: str
) -> list[dict[str, Any]]:
    from types import SimpleNamespace

    from src.client import async_session, get_embedding_model, get_milvus_service
    from src.inference import bindings as inference_bindings
    from src.llm.service import LLMService
    from src.relation.documents.service import DocumentService as RelationDocs
    from src.relation.documents.versioning import DocumentFilter
    from src.retrieval.service import RetrievalService
    from src.vector.documents.service import DocumentService as VectorDocs

    out = []
    async with async_session() as db:
        # 独立脚本不经过 FastAPI lifespan：先把角色绑定快照灌进内存。
        await inference_bindings.bootstrap(db)
        milvus = await get_milvus_service()
        relation_docs = RelationDocs(db)
        relation_service = SimpleNamespace(documentService=relation_docs)
        llm = LLMService(
            None,
            embedding_model=get_embedding_model(),
            relation_service=relation_service,
        )
        vector_docs = VectorDocs(
            milvus_service=milvus,
            relation_service=relation_service,
            llm_service=llm,
        )
        service = RetrievalService(
            llm_service=llm,
            document_service=vector_docs,
            relation_db=db,
            relation_docs=relation_docs,
        )
        for row in rows:
            filters = row.get("filters") or {}
            result = await service.retrieve(
                query=row["query"],
                sources=[
                    {
                        "database_name": args.database,
                        "collection_name": collection_name,
                    }
                ],
                document_filter=DocumentFilter(
                    status=filters.get("status", "active"),
                    as_of=filters.get("as_of"),
                    domain=filters.get("domain"),
                    language=filters.get("language"),
                ),
                deep=bool(row.get("deep", False)),
                rerank=not bool(row.get("no_rerank", False)),
                limit=int(row.get("top_k") or args.top_k),
            )
            out.append(
                {
                    "citations": result.citations,
                    "elapsed_ms": result.trace.get("elapsed_ms", 0),
                    "degraded": result.degraded,
                }
            )
    return out


def run_live(rows: list[dict[str, Any]], args) -> list[dict[str, Any]]:
    return asyncio.run(_run_retrieval(rows, args, args.collection))


async def _cleanup_seed(
    collection_name: str, database_name: str, temp_dir: Path
) -> None:
    from sqlalchemy import delete, select

    from src.client import async_session, get_milvus_service
    from src.models import (
        Collection,
        Document,
        DocumentChunk,
        KbReviewCandidate,
    )

    async with async_session() as db:
        collection = (
            await db.execute(select(Collection).where(Collection.name == collection_name))
        ).scalar_one_or_none()
        if collection is not None:
            doc_ids = list(
                (
                    await db.execute(
                        select(Document.id).where(
                            Document.collection_id == collection.id
                        )
                    )
                ).scalars().all()
            )
            if doc_ids:
                await db.execute(
                    delete(KbReviewCandidate).where(
                        KbReviewCandidate.document_id.in_(doc_ids)
                        | KbReviewCandidate.matched_document_id.in_(doc_ids)
                    )
                )
                await db.execute(
                    delete(DocumentChunk).where(DocumentChunk.doc_id.in_(doc_ids))
                )
                await db.execute(delete(Document).where(Document.id.in_(doc_ids)))
            await db.execute(delete(Collection).where(Collection.id == collection.id))
            await db.commit()
    milvus = await get_milvus_service()
    milvus.use_database(database_name)
    if milvus.has_collection(collection_name=collection_name):
        milvus.drop_collection(collection_name=collection_name)
    shutil.rmtree(temp_dir, ignore_errors=True)


async def _seed_collection(
    args,
    corpus: list[dict[str, Any]],
    *,
    collection_name: str,
    temp_dir: Path,
) -> None:
    from sqlalchemy import select

    from src.client import async_session, get_embedding_model, get_milvus_service
    from src.inference import bindings as inference_bindings
    from src.models import Database
    from src.relation.collections.service import (
        CollectionService as RelationCollectionService,
    )
    from src.relation.documents.ingest import ingest_document_file
    from src.relation.documents.service import DocumentService
    from src.vector.collections.service import (
        CollectionService as VectorCollectionService,
    )

    async with async_session() as db:
        await inference_bindings.bootstrap(db)
        database = (
            await db.execute(select(Database).where(Database.name == args.database))
        ).scalar_one_or_none()
        if database is None:
            raise RuntimeError(f"知识库不存在：{args.database}")
        collection = await RelationCollectionService(db).collection_create_service(
            name=collection_name,
            database_id=database.id,
            description="rag golden eval temporary collection",
        )
        milvus = await get_milvus_service()
        await VectorCollectionService(milvus).collection_create_service(
            collection_name=collection_name,
            database_name=args.database,
            description="rag golden eval temporary collection",
        )
        embedding = get_embedding_model()
        pg_service = DocumentService(db)
        for index, item in enumerate(corpus):
            filename = f"{index:02d}-{item['id']}.md"
            source = temp_dir / filename
            source.write_text(item["content"], encoding="utf-8")
            content = source.read_bytes()
            await ingest_document_file(
                db=db,
                pg_service=pg_service,
                milvus=milvus,
                embedding_model=embedding,
                collection_id=collection.id,
                collection_name=collection_name,
                database_name=args.database,
                user_id=None,
                user_name="rag-eval",
                tenant_id=database.tenant_id,
                stored_path=source,
                relative_path=filename,
                title=item["title"],
                digest=hashlib.sha256(content).hexdigest(),
                size_bytes=len(content),
                doc_group_id=item["doc_group_id"],
                version_label=item["version_label"],
                status=item["status"],
                domain=item.get("domain"),
                language=item.get("language"),
                unlink_file_on_error=True,
            )


async def run_live_seeded(
    rows: list[dict[str, Any]], args, corpus: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """在隔离临时集合中导入固定 golden 语料并评测，结束后清理集合/文档/向量/原文。"""
    collection_name = f"rag_eval_{uuid.uuid4().hex[:8]}"
    temp_dir = Path(tempfile.mkdtemp(prefix="rag-eval-corpus-"))
    meta = {
        "seeded": True,
        "collection": collection_name,
        "database": args.database,
        "documents": len(corpus),
    }
    cleanup_error: str | None = None
    try:
        await _seed_collection(
            args,
            corpus,
            collection_name=collection_name,
            temp_dir=temp_dir,
        )
        live = await _run_retrieval(rows, args, collection_name)
    finally:
        try:
            await _cleanup_seed(collection_name, args.database, temp_dir)
        except Exception as exc:  # noqa: BLE001 清理失败要显式报出，不掩盖原始评测结果
            cleanup_error = f"{type(exc).__name__}: {exc}"
            print(f"WARN: golden eval 临时集合清理失败：{cleanup_error}", file=sys.stderr)
    meta["cleaned"] = cleanup_error is None
    if cleanup_error:
        meta["cleanup_error"] = cleanup_error
    return live, meta


def self_test(rows: list[dict[str, Any]], args) -> dict[str, Any]:
    """离线可重复自检：根据 golden 期望构造理想检索结果，验证聚合与阈值门。"""
    def fake_retrieval(row: dict[str, Any]) -> dict[str, Any]:
        if row.get("unanswerable"):
            return {"citations": [], "elapsed_ms": 12}
        title = (row.get("expected_titles") or [row["query"]])[0]
        return {
            "citations": [
                {
                    "title": title,
                    "version_label": row.get("expected_version_label"),
                    "status": "active",
                    "relevance_score": 0.92,
                    "usage": "retrieved",
                }
            ],
            "elapsed_ms": 25,
        }

    return build_report(rows, fake_retrieval, args)


def main() -> int:
    parser = argparse.ArgumentParser(description="RAG golden 评测门")
    parser.add_argument("--golden", default=str(DEFAULT_GOLDEN))
    parser.add_argument("--database", default="game")
    parser.add_argument("--collection", default="test")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--json-out", default=None)
    parser.add_argument("--min-hit", type=float, default=0.6)
    parser.add_argument("--min-mrr", type=float, default=0.4)
    parser.add_argument("--min-citation-accuracy", type=float, default=0.6)
    parser.add_argument("--max-unsupported", type=float, default=0.25)
    parser.add_argument("--max-old-version-error", type=float, default=0.0)
    parser.add_argument("--self-test", action="store_true", help="离线自检（不连接 PG/Milvus/模型）")
    parser.add_argument(
        "--seed",
        action="store_true",
        help="在目标知识库创建临时隔离集合，导入 golden 语料后评测并自动清理",
    )
    parser.add_argument("--seed-corpus", default=str(DEFAULT_CORPUS))
    args = parser.parse_args()
    try:
        rows = load_golden(Path(args.golden))
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    seed_meta: dict[str, Any] | None = None
    if args.self_test:
        report = self_test(rows, args)
    else:
        try:
            if args.seed:
                corpus = load_corpus(Path(args.seed_corpus))
                live, seed_meta = asyncio.run(run_live_seeded(rows, args, corpus))
            else:
                live = run_live(rows, args)
        except Exception as exc:  # noqa: BLE001
            print(f"ERROR: live 检索失败：{type(exc).__name__}: {exc}", file=sys.stderr)
            return 2
        lookup = {row["id"]: item for row, item in zip(rows, live)}
        report = build_report(rows, lambda row: lookup[row["id"]], args)
        if seed_meta is not None:
            report["seed"] = seed_meta
    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"metrics": report["metrics"], "passed": report["passed"], "problems": report["problems"]}, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
