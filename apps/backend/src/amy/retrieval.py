"""Amy 检索引擎：查询准备 + 向量/词法混合（RRF）+ 有限预算的自适应追搜。"""

from __future__ import annotations

import os
import re
from time import perf_counter
from typing import Any

from fastapi import HTTPException
from sqlalchemy import case, func, or_, select, tuple_

from src.llm.service import LLMService
from src.middleware.logger import config_logger
from src.models import Collection, Database, Document, DocumentChunk
from src.relation.documents.versioning import DocumentFilter, document_filter_clause
from src.vector.documents.fusion import rrf_merge
from src.vector.documents.service import DocumentService

DEFAULT_LIMIT = 10
MAX_ROUNDS_DEFAULT = 3
RESEARCH_BUDGET_SECONDS_DEFAULT = 20.0
RESEARCH_TOKEN_BUDGET_DEFAULT = 6000
RESEARCH_MAX_CITATIONS = 6

_REFERENTIAL_RE = re.compile(
    r"(这个|那个|它|它们|上述|前面|上面|继续|还有|那呢|这些|那些|该|此|"
    r"this|that|these|those|it|they|above|previous|continue)",
    re.IGNORECASE,
)
_STOP_TERMS = {
    "什么", "怎么", "如何", "哪些", "多少", "请问", "一下", "的是", "是什", "哪个",
    "是否", "可以", "能否", "帮我", "告诉", "知道", "我们", "你们", "他们", "以及",
    "the", "and", "for", "with", "what", "how", "why", "please",
}


def _last_user_message(history: list[dict[str, str]] | None) -> str | None:
    for item in reversed(history or []):
        if item.get("role") == "user" and (item.get("content") or "").strip():
            return str(item["content"]).strip()
    return None


def prepare_query(message: str, history: list[dict[str, str]] | None = None) -> str:
    """短指代/追问把上一轮用户问题带入；其余保持原问题，避免无谓改写。"""
    text = (message or "").strip()
    if not text:
        return text
    previous = _last_user_message(history)
    if not previous:
        return text
    referential = bool(_REFERENTIAL_RE.search(text))
    too_short = len(text) <= 8 and not re.search(r"[A-Za-z0-9_]{4,}", text)
    if referential or too_short:
        return f"{previous}\n{text}"[:800]
    return text


def extract_terms(query: str) -> list[str]:
    """提取适合 ILIKE 精确匹配的词：英文标识符/词 + 中文二元组。"""
    text = query or ""
    terms: list[str] = []
    for token in re.findall(r"[A-Za-z0-9_][A-Za-z0-9_.:/-]{1,}", text):
        if token.lower() not in _STOP_TERMS:
            terms.append(token)
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", text):
        if len(run) <= 4:
            if run not in _STOP_TERMS:
                terms.append(run)
            continue
        for i in range(len(run) - 1):
            gram = run[i : i + 2]
            if gram not in _STOP_TERMS:
                terms.append(gram)
    out: list[str] = []
    seen: set[str] = set()
    for term in terms:
        key = term.lower()
        if key not in seen:
            seen.add(key)
            out.append(term)
        if len(out) >= 12:
            break
    return out


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def lexical_search(
    relation_db,
    sources: list[tuple[str, str]],
    query: str,
    *,
    limit: int = DEFAULT_LIMIT,
    document_filter: DocumentFilter | None = None,
) -> list[dict[str, Any]]:
    """Postgres trigram/ILIKE 词法召回：仅参与已授权且启用的 chunk。"""
    if not sources or not query.strip():
        return []
    terms = extract_terms(query)
    if not terms:
        return []
    clauses = [
        DocumentChunk.content.ilike(f"%{_escape_like(term)}%", escape="\\")
        for term in terms
    ]
    score_expr = sum(case((clause, 1), else_=0) for clause in clauses)
    stmt = (
        select(
            DocumentChunk.id.label("chunk_id"),
            DocumentChunk.doc_id,
            DocumentChunk.content,
            Database.name.label("database_name"),
            Collection.name.label("collection_name"),
            score_expr.label("lexical_score"),
        )
        .join(Document, Document.id == DocumentChunk.doc_id)
        .join(Collection, Collection.id == Document.collection_id)
        .join(Database, Database.id == Collection.database_id)
        .where(
            DocumentChunk.enabled.is_not(False),
            document_filter_clause(document_filter),
            or_(*clauses),
            tuple_(Database.name, Collection.name).in_(sources),
        )
        .order_by(score_expr.desc(), DocumentChunk.id.desc())
        .limit(limit)
    )
    rows = (await relation_db.execute(stmt)).all()
    return [
        {
            "doc_id": str(row.doc_id),
            "chunk_id": int(row.chunk_id),
            "distance": None,
            "database_name": row.database_name,
            "collection_name": row.collection_name,
            "text": row.content,
            "lexical_score": int(row.lexical_score or 0),
        }
        for row in rows
    ]


async def _vector_run(
    document_service: DocumentService,
    sources: list[tuple[str, str]],
    query: str,
    *,
    limit: int = DEFAULT_LIMIT,
    filters: dict[tuple[str, str], str] | None = None,
) -> list[dict[str, Any]]:
    if len(sources) == 1:
        database_name, collection_name = sources[0]
        raw = await document_service.document_query_service(
            database_name=database_name,
            collection_name=collection_name,
            data=query,
            limit=limit,
            filter_expr=(filters or {}).get((database_name, collection_name)),
        )
        out = []
        for hit in raw:
            entity = hit.get("entity") or {}
            if not entity.get("doc_id") or entity.get("chunk_id") is None:
                continue
            out.append(
                {
                    "doc_id": entity.get("doc_id"),
                    "chunk_id": entity.get("chunk_id"),
                    "distance": hit.get("distance"),
                    "database_name": database_name,
                    "collection_name": collection_name,
                }
            )
        return out
    return await document_service.documents_query_multi_service(
        data=query, sources=sources, limit=limit, filter_exprs=filters
    )


async def _eligible_doc_filter_expr(
    relation_db,
    pairs: list[tuple[str, str]],
    document_filter: DocumentFilter | None,
) -> str | None:
    """把统一文档过滤条件下推到向量检索（PG 计算 doc_id；过多或异常则交给 hydrate 兜底）。"""
    if relation_db is None or not hasattr(relation_db, "execute"):
        return None
    try:
        rows = await relation_db.execute(
            select(Document.id)
            .join(Collection, Collection.id == Document.collection_id)
            .join(Database, Database.id == Collection.database_id)
            .where(
                tuple_(Database.name, Collection.name).in_(pairs),
                document_filter_clause(document_filter),
            )
        )
        ids = [str(value) for value in rows.scalars().all()]
    except Exception:  # noqa: BLE001 测试桩/旧 schema 不阻塞检索；正文补全仍会过滤
        return None
    if not ids:
        return ""
    if len(ids) > 500:
        return None
    quoted = ", ".join('"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"' for value in ids)
    return f"doc_id in [{quoted}]"


def _filter_trace(document_filter: DocumentFilter | None) -> dict[str, Any]:
    filt = document_filter or DocumentFilter()
    as_of = filt.as_of
    if as_of is not None and not isinstance(as_of, str):
        as_of = as_of.isoformat()
    return {
        "status": filt.status,
        "as_of": as_of,
        "domain": filt.domain,
        "language": filt.language,
        "doc_group_id": filt.doc_group_id,
    }


async def retrieve_once(
    *,
    llm_service: LLMService,
    document_service: DocumentService,
    relation_db,
    relation_docs,
    query: str,
    sources: list[dict[str, str]],
    limit: int = DEFAULT_LIMIT,
    user_id: int | None = None,
    permission_service=None,
    document_filter: DocumentFilter | None = None,
    rerank: bool = True,
) -> tuple[list[dict[str, Any]], list[str], dict[str, Any], str | None]:
    """单轮：向量 + 词法 → RRF → 正文补全 → 可选重排 → citation。"""
    started = perf_counter()
    pairs = [(item["database_name"], item["collection_name"]) for item in sources]
    degraded: str | None = None
    effective_filter = document_filter or DocumentFilter()
    filters: dict[tuple[str, str], str] | None = None
    if permission_service is not None and user_id is not None:
        from src.vector.documents.acl import build_source_filters  # noqa: PLC0415

        filters = await build_source_filters(permission_service, user_id, pairs)
    doc_expr = await _eligible_doc_filter_expr(relation_db, pairs, effective_filter)
    if doc_expr is not None:
        filters = dict(filters or {})
        for pair in pairs:
            existing = filters.get(pair)
            if existing == "":
                continue
            if doc_expr == "":
                filters[pair] = ""
            elif existing:
                filters[pair] = f"({existing}) and ({doc_expr})"
            else:
                filters[pair] = doc_expr
    vector_run = await _vector_run(
        document_service, pairs, query, limit=limit, filters=filters
    )
    lexical_run: list[dict[str, Any]] = []
    try:
        try:
            lexical_run = await lexical_search(
                relation_db, pairs, query, limit=limit, document_filter=effective_filter
            )
        except TypeError:  # 兼容旧测试桩签名
            lexical_run = await lexical_search(relation_db, pairs, query, limit=limit)
    except Exception as exc:  # noqa: BLE001 词法异常回退向量并标记降级
        config_logger.warning("amy lexical search degraded: %s", type(exc).__name__)
        degraded = "lexical_unavailable"

    if permission_service is not None and user_id is not None:
        vector_run = await permission_service.filter_chunk_hits(user_id, vector_run)
        lexical_run = await permission_service.filter_chunk_hits(user_id, lexical_run)
    vector_candidates = len(vector_run)
    lexical_candidates = len(lexical_run)
    candidates = vector_candidates + lexical_candidates
    merged = rrf_merge([run for run in (vector_run, lexical_run) if run]) if (vector_run or lexical_run) else []
    output: list[dict[str, Any]] = []
    if merged:
        try:
            hydrated = await llm_service.hydrate_texts(
                merged, limit=len(merged), document_filter=effective_filter
            )
        except TypeError:  # 兼容旧测试桩签名
            hydrated = await llm_service.hydrate_texts(merged, limit=len(merged))
        if hydrated:
            if not rerank:
                output = hydrated[:limit]
            else:
                try:
                    output = await llm_service.rerank_items(query, hydrated)
                except Exception as exc:  # noqa: BLE001 重排不可用回退 RRF 顺序
                    config_logger.warning("amy rerank unavailable: %s", type(exc).__name__)
                    degraded = degraded or "rerank_unavailable"
                    output = hydrated[:limit]
    citations, source_texts = await build_citations(output, relation_docs)
    trace = {
        "queries": [query],
        "rounds": 1,
        "candidates": candidates,
        "vector_candidates": vector_candidates,
        "lexical_candidates": lexical_candidates,
        "returned": len(citations),
        "degraded": degraded,
        "elapsed_ms": int((perf_counter() - started) * 1000),
        "strategy": "single",
        "rerank": bool(rerank),
        "filter": _filter_trace(effective_filter),
        "top_k": limit,
    }
    return citations, source_texts, trace, degraded


async def build_citations(
    output: list[dict[str, Any]], relation_docs
) -> tuple[list[dict[str, Any]], list[str]]:
    citations: list[dict[str, Any]] = []
    source_texts: list[str] = []
    if not output or relation_docs is None:
        return citations, source_texts
    locations = await relation_docs.document_locations(
        [str(item.get("doc_id")) for item in output if item.get("doc_id")]
    )
    for item in output:
        doc_id = str(item.get("doc_id") or "")
        if not doc_id:
            continue
        location = locations.get(doc_id)
        try:
            described = await relation_docs.document_describe_service(doc_id)
        except Exception:  # noqa: BLE001 单条描述失败不能把整轮检索变成不可用
            described = None
        if not location or not described:
            continue
        text = " ".join(str(item.get("text") or "").split())
        if not text:
            continue
        chunk_id = item.get("chunk_id")
        index = len(citations) + 1
        locator = {"chunk_id": chunk_id} if chunk_id is not None else None
        for key in ("section_path", "ordinal", "page"):
            value = item.get(key)
            if value is not None:
                if locator is None:
                    locator = {}
                locator[key] = value
        citations.append(
            {
                "index": index,
                "source_type": "kb",
                "title": described.get("title") or "未命名文档",
                "document_id": described.get("id") or doc_id,
                "chunk_id": chunk_id,
                "database_name": location.get("database_name"),
                "collection_name": location.get("collection_name"),
                "snippet": text[:260],
                "relevance_score": item.get("relevance_score"),
                "available": True,
                "usage": "retrieved",
                "locator": locator,
                "section_path": item.get("section_path"),
                "ordinal": item.get("ordinal"),
                "page": item.get("page"),
            }
        )
        for key in (
            "doc_group_id",
            "version_label",
            "status",
            "valid_from",
            "valid_to",
            "domain",
            "language",
            "source_url",
        ):
            value = described.get(key)
            if value is not None:
                citations[-1][key] = value
        source_texts.append(text[:1800])
    return citations, source_texts


def alternate_queries(message: str, base_query: str, history: list[dict[str, str]] | None) -> list[str]:
    candidates: list[str] = []
    if base_query.strip() and base_query.strip() != (message or "").strip():
        candidates.append(message.strip())
    keywords = " ".join(extract_terms(message)[:6]).strip()
    if keywords:
        candidates.append(keywords)
    previous = _last_user_message(history)
    if previous and previous not in base_query:
        candidates.append(f"{previous}\n{message}".strip()[:800])
    out: list[str] = []
    for item in candidates:
        if item and item not in out and item != base_query:
            out.append(item)
    return out


def research_max_rounds() -> int:
    raw = os.environ.get("AMY_RESEARCH_MAX_ROUNDS")
    if raw is None:
        return MAX_ROUNDS_DEFAULT
    try:
        return max(1, min(5, int(raw)))
    except (TypeError, ValueError):
        return MAX_ROUNDS_DEFAULT


def research_budget_seconds() -> float:
    raw = os.environ.get("AMY_RESEARCH_BUDGET_SECONDS")
    if raw is None:
        return RESEARCH_BUDGET_SECONDS_DEFAULT
    try:
        return max(0.5, float(raw))
    except (TypeError, ValueError):
        return RESEARCH_BUDGET_SECONDS_DEFAULT


def research_token_budget() -> int:
    raw = os.environ.get("AMY_RESEARCH_TOKEN_BUDGET")
    if raw is None:
        return RESEARCH_TOKEN_BUDGET_DEFAULT
    try:
        return max(500, int(raw))
    except (TypeError, ValueError):
        return RESEARCH_TOKEN_BUDGET_DEFAULT


async def retrieve_with_policy(
    *,
    llm_service: LLMService,
    document_service: DocumentService,
    relation_db,
    relation_docs,
    message: str,
    history: list[dict[str, str]] | None,
    intent: str,
    sources: list[dict[str, str]],
    max_rounds: int | None = None,
    budget_seconds: float | None = None,
    user_id: int | None = None,
    permission_service=None,
    document_filter: DocumentFilter | None = None,
    deep: bool = False,
    rerank: bool = True,
    limit: int | None = None,
) -> tuple[list[dict[str, Any]], list[str], dict[str, Any], str | None]:
    started = perf_counter()
    base_query = prepare_query(message, history)
    if intent == "research" or deep:
        rounds_limit = max_rounds if max_rounds is not None else research_max_rounds()
        budget = budget_seconds if budget_seconds is not None else research_budget_seconds()
        token_budget = research_token_budget()
        planned = [base_query] + alternate_queries(message, base_query, history)
        planned = planned[:rounds_limit]
    else:
        budget = budget_seconds if budget_seconds is not None else None
        token_budget = None
        planned = [base_query]
    citations: list[dict[str, Any]] = []
    source_texts: list[str] = []
    seen: set[tuple[Any, Any]] = set()
    queries: list[str] = []
    total_candidates = 0
    total_vector_candidates = 0
    total_lexical_candidates = 0
    degraded: str | None = None
    stopped = "sufficient"
    rounds = 0
    for index, query in enumerate(planned):
        if index > 0:
            if len(citations) >= RESEARCH_MAX_CITATIONS:
                stopped = "sufficient"
                break
            if not planned[index]:
                continue
        if budget is not None and index > 0 and (perf_counter() - started) > budget:
            stopped = "budget"
            break
        queries.append(query)
        rounds += 1
        try:
            found, texts, one_trace, one_degraded = await retrieve_once(
                llm_service=llm_service,
                document_service=document_service,
                relation_db=relation_db,
                relation_docs=relation_docs,
                query=query,
                sources=sources,
                user_id=user_id,
                permission_service=permission_service,
                **(
                    {"document_filter": document_filter or DocumentFilter()}
                ),
                **({"rerank": rerank} if not rerank else {}),
                **({"limit": limit} if limit is not None else {}),
            )
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001 单轮失败保留已得到证据，整体降级
            config_logger.warning("amy retrieval round failed: %s", type(exc).__name__)
            degraded = "retrieval_failed"
            stopped = "error"
            break
        total_candidates += int(one_trace.get("candidates") or 0)
        total_vector_candidates += int(one_trace.get("vector_candidates") or 0)
        total_lexical_candidates += int(one_trace.get("lexical_candidates") or 0)
        if one_degraded:
            degraded = one_degraded
        new_count = 0
        for citation, text in zip(found, texts):
            key = (citation.get("document_id"), citation.get("chunk_id"))
            if key in seen:
                continue
            seen.add(key)
            citation["index"] = len(citations) + 1
            citations.append(citation)
            source_texts.append(text)
            new_count += 1
        if new_count == 0:
            if index == 0 and len(planned) > 1:
                continue
            stopped = "no_new_evidence" if citations else "no_hits"
            break
        if token_budget is not None and int(sum(len(t) for t in source_texts) / 4) >= token_budget:
            stopped = "token_budget"
            break
    estimated_tokens = int(sum(len(t) for t in source_texts) / 4)
    trace = {
        "queries": queries,
        "rounds": rounds,
        "candidates": total_candidates,
        "vector_candidates": total_vector_candidates,
        "lexical_candidates": total_lexical_candidates,
        "returned": len(citations),
        "estimated_tokens": estimated_tokens,
        "degraded": degraded,
        "elapsed_ms": int((perf_counter() - started) * 1000),
        "strategy": "bounded" if (intent == "research" or deep) else "single",
        "stopped": stopped,
        "rerank": bool(rerank),
        "filter": _filter_trace(document_filter),
        "top_k": limit or DEFAULT_LIMIT,
    }
    return citations, source_texts, trace, degraded
