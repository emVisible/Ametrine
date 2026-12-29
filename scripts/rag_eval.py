#!/usr/bin/env python3
"""RAG golden 评测门：检索命中/MRR/引用正确率/无据证据率/旧版本误答与延迟。

默认对当前 Ametrine 知识库跑固定 golden set（需 PG/Milvus/embedding 就绪）：
    apps/backend/.venv/bin/python scripts/rag_eval.py \
        --golden apps/backend/tests/fixtures/rag_golden.jsonl \
        --database game --collection test --json-out /tmp/rag-eval.json

离线自检（不连库，验证指标与阈值门逻辑）：
    apps/backend/.venv/bin/python scripts/rag_eval.py --self-test

退出码：0 通过阈值；1 指标未过阈值；2 参数/环境错误。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "apps" / "backend"
sys.path.insert(0, str(BACKEND))
DEFAULT_GOLDEN = BACKEND / "tests" / "fixtures" / "rag_golden.jsonl"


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
        if expected_version and citation.get("version_label") not in (None, expected_version):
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
                or c.get("version_label") in (None, row.get("expected_version_label"))
            )
        ]
        citation_correct = bool(relevant) if expected else True
    old_version_error = False
    forbidden_versions = set(row.get("forbidden_versions") or [])
    forbidden_titles = list(row.get("forbidden_titles") or []) + list(row.get("excluded_titles") or [])
    if row.get("old_version_should_not_appear") or forbidden_versions or forbidden_titles:
        for citation in citations:
            if citation.get("version_label") in forbidden_versions:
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


def run_live(rows: list[dict[str, Any]], args) -> list[dict[str, Any]]:
    from types import SimpleNamespace

    from src.client import async_session, get_embedding_model, get_milvus_service
    from src.llm.service import LLMService
    from src.relation.documents.service import DocumentService as RelationDocs
    from src.relation.documents.versioning import DocumentFilter
    from src.retrieval.service import RetrievalService
    from src.vector.documents.service import DocumentService as VectorDocs

    async def _run():
        out = []
        async with async_session() as db:
            llm = LLMService(None, embedding_model=get_embedding_model())
            milvus = await get_milvus_service()
            relation_docs = RelationDocs(db)
            vector_docs = VectorDocs(
                milvus_service=milvus,
                relation_service=SimpleNamespace(documentService=relation_docs),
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
                    sources=[{"database_name": args.database, "collection_name": args.collection}],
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

    return asyncio.run(_run())


def self_test(rows: list[dict[str, Any]], args) -> dict[str, Any]:
    """离线可重复自检：根据 golden 期望构造理想检索结果，验证聚合与阈值门。"""
    by_id = {row["id"]: row for row in rows}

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
    args = parser.parse_args()
    try:
        rows = load_golden(Path(args.golden))
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if args.self_test:
        report = self_test(rows, args)
    else:
        try:
            live = run_live(rows, args)
        except Exception as exc:  # noqa: BLE001
            print(f"ERROR: live 检索失败：{type(exc).__name__}: {exc}", file=sys.stderr)
            return 2
        lookup = {row["id"]: item for row, item in zip(rows, live)}
        report = build_report(rows, lambda row: lookup[row["id"]], args)
    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"metrics": report["metrics"], "passed": report["passed"], "problems": report["problems"]}, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
