"""统一知识库检索服务：Amy / 命中测试 / Agent KB 工具 / 上下文引用的单一入口。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from src.amy.retrieval import retrieve_with_policy
from src.relation.documents.versioning import DocumentFilter


@dataclass
class RetrievalResult:
    citations: list[dict[str, Any]]
    source_texts: list[str]
    trace: dict[str, Any]
    degraded: str | None = None

    @property
    def mode(self) -> str:
        if self.trace.get("rerank") is False:
            return "vector"
        if self.degraded == "rerank_unavailable":
            return "vector"
        return "rerank"

    def results(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for index, citation in enumerate(self.citations):
            text = self.source_texts[index] if index < len(self.source_texts) else ""
            item = {
                "doc_id": citation.get("document_id"),
                "document_title": citation.get("title"),
                "title": citation.get("title"),
                "chunk_id": citation.get("chunk_id"),
                "relevance_score": citation.get("relevance_score"),
                "score": citation.get("relevance_score"),
                "snippet": citation.get("snippet"),
                "text": text or citation.get("snippet") or "",
                "database_name": citation.get("database_name"),
                "collection_name": citation.get("collection_name"),
            }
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
                if citation.get(key) is not None:
                    item[key] = citation.get(key)
            out.append(item)
        return out[:limit] if limit is not None else out


class RetrievalService:
    def __init__(
        self,
        *,
        llm_service,
        document_service,
        relation_db,
        relation_docs,
    ):
        self.llm_service = llm_service
        self.document_service = document_service
        self.relation_db = relation_db
        self.relation_docs = relation_docs

    async def retrieve(
        self,
        *,
        query: str,
        sources: list[dict[str, str]],
        history: list[dict[str, str]] | None = None,
        intent: str = "answer",
        user_id: int | None = None,
        permission_service=None,
        document_filter: DocumentFilter | None = None,
        deep: bool = False,
        rerank: bool = True,
        max_rounds: int | None = None,
        budget_seconds: float | None = None,
        limit: int | None = None,
    ) -> RetrievalResult:
        citations, source_texts, trace, degraded = await retrieve_with_policy(
            llm_service=self.llm_service,
            document_service=self.document_service,
            relation_db=self.relation_db,
            relation_docs=self.relation_docs,
            message=query,
            history=history,
            intent=intent,
            sources=sources,
            max_rounds=max_rounds,
            budget_seconds=budget_seconds,
            user_id=user_id,
            permission_service=permission_service,
            document_filter=document_filter,
            deep=deep,
            rerank=rerank,
            limit=limit,
        )
        return RetrievalResult(
            citations=citations,
            source_texts=source_texts,
            trace=trace,
            degraded=degraded,
        )
