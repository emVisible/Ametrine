"""Isla M2：查询准备、混合检索与有预算追搜的基础测试。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from src.isla.retrieval import (
    extract_terms,
    prepare_query,
    retrieve_once,
    retrieve_with_policy,
)


def test_prepare_query_uses_previous_turn_only_for_short_or_referential_followups():
    history = [{"role": "user", "content": "Ametrine 的报销标准是什么"}, {"role": "assistant", "content": "..."}]
    assert prepare_query("那出差呢", history) == "Ametrine 的报销标准是什么\n那出差呢"
    assert prepare_query("那这个怎么算", history).startswith("Ametrine 的报销标准是什么")
    assert prepare_query("帮我写一首关于秋天的短诗", history) == "帮我写一首关于秋天的短诗"


def test_extract_terms_keeps_codes_and_chinese_bigrams():
    terms = extract_terms("ERR_QUOTA_EXCEEDED 时报销标准是什么？")
    assert "ERR_QUOTA_EXCEEDED" in terms
    assert "报销" in terms and "标准" in terms
    assert "什么" not in terms


class _FakeLLM:
    def __init__(self, fail_rerank=False):
        self.fail_rerank = fail_rerank
        self.rerank_calls = 0

    async def hydrate_texts(self, ranked, limit=10):
        return [dict(item, text=f"正文-{item.get('chunk_id')}") for item in ranked[:limit]]

    async def rerank_items(self, query, items):
        self.rerank_calls += 1
        if self.fail_rerank:
            raise RuntimeError("rerank unavailable")
        return list(reversed(items))


class _FakeDocs:
    async def document_query_service(self, **kwargs):
        return [{"entity": {"doc_id": "doc-v", "chunk_id": 2}, "distance": 0.1}]

    async def documents_query_multi_service(self, **kwargs):
        return [{"doc_id": "doc-v", "chunk_id": 2, "distance": 0.1}]


class _FakeRelationDocs:
    async def document_locations(self, ids):
        return {str(i): {"database_name": "kb", "collection_name": "c"} for i in ids}

    async def document_describe_service(self, doc_id):
        return {"id": doc_id, "title": f"标题-{doc_id}"}


def _patch_lexical(monkeypatch, hits=None, fail=False):
    async def fake_lexical(relation_db, sources, query, limit=10):
        if fail:
            raise RuntimeError("trigram unavailable")
        return hits if hits is not None else [
            {
                "doc_id": "doc-l",
                "chunk_id": 7,
                "distance": None,
                "database_name": "kb",
                "collection_name": "c",
                "text": "词法正文",
            }
        ]

    monkeypatch.setattr("src.isla.retrieval.lexical_search", fake_lexical)


def test_retrieve_once_merges_vector_and_lexical_routes_into_citations(monkeypatch):
    _patch_lexical(monkeypatch)
    out = asyncio.run(
        retrieve_once(
            llm_service=_FakeLLM(),
            document_service=_FakeDocs(),
            relation_db=SimpleNamespace(),
            relation_docs=_FakeRelationDocs(),
            query="ERR_QUOTA_EXCEEDED",
            sources=[{"database_name": "kb", "collection_name": "c"}],
        )
    )
    citations, texts, trace, degraded = out
    assert degraded is None
    assert {c["chunk_id"] for c in citations} == {2, 7}
    assert {c["document_id"] for c in citations} == {"doc-l", "doc-v"}
    assert trace["strategy"] == "single" and trace["candidates"] == 2
    assert texts and all("正文" in text for text in texts)


def test_retrieve_once_falls_back_to_vector_when_lexical_or_rerank_fails(monkeypatch):
    _patch_lexical(monkeypatch, fail=True)
    citations, _texts, trace, degraded = asyncio.run(
        retrieve_once(
            llm_service=_FakeLLM(),
            document_service=_FakeDocs(),
            relation_db=SimpleNamespace(),
            relation_docs=_FakeRelationDocs(),
            query="Q3",
            sources=[{"database_name": "kb", "collection_name": "c"}],
        )
    )
    assert degraded == "lexical_unavailable"
    assert [c["chunk_id"] for c in citations] == [2]

    _patch_lexical(monkeypatch, fail=True)
    _citations, _texts2, _trace2, degraded2 = asyncio.run(
        retrieve_once(
            llm_service=_FakeLLM(fail_rerank=True),
            document_service=_FakeDocs(),
            relation_db=SimpleNamespace(),
            relation_docs=_FakeRelationDocs(),
            query="Q3",
            sources=[{"database_name": "kb", "collection_name": "c"}],
        )
    )
    assert degraded2 == "lexical_unavailable"


def test_research_policy_tries_alternate_query_and_stops_after_zero_new(monkeypatch):
    calls = []

    async def fake_once(**kwargs):
        calls.append(kwargs["query"])
        if len(calls) == 1:
            return [], [], {"candidates": 0, "degraded": None}, None
        if len(calls) == 2:
            return (
                [
                    {
                        "index": 1,
                        "source_type": "kb",
                        "title": "T",
                        "document_id": "d",
                        "chunk_id": 1,
                        "database_name": "kb",
                        "collection_name": "c",
                        "snippet": "s",
                        "available": True,
                        "usage": "retrieved",
                    }
                ],
                ["text"],
                {"candidates": 1, "degraded": None},
                None,
            )
        return [], [], {"candidates": 0, "degraded": None}, None

    monkeypatch.setattr("src.isla.retrieval.retrieve_once", fake_once)
    citations, _texts, trace, _degraded = asyncio.run(
        retrieve_with_policy(
            llm_service=_FakeLLM(),
            document_service=_FakeDocs(),
            relation_db=SimpleNamespace(),
            relation_docs=_FakeRelationDocs(),
            message="对比 A 和 B 的差异",
            history=[],
            intent="research",
            sources=[{"database_name": "kb", "collection_name": "c"}],
            max_rounds=3,
            budget_seconds=10,
        )
    )
    assert len(calls) >= 2
    assert len(citations) == 1 and citations[0]["index"] == 1
    assert trace["strategy"] == "bounded"
    assert trace["rounds"] == len(calls)


def test_research_policy_respects_max_rounds_and_budget(monkeypatch):
    calls = []

    async def fake_once(**kwargs):
        calls.append(1)
        return (
            [
                {
                    "index": 1,
                    "source_type": "kb",
                    "title": "T",
                    "document_id": f"d-{len(calls)}",
                    "chunk_id": len(calls),
                    "available": True,
                    "usage": "retrieved",
                }
            ]
            if False
            else [],
            [],
            {"candidates": 0, "degraded": None},
            None,
        )

    # 零命中且每轮都返回新文档时，max_rounds 限制必须生效；单测用带唯一 doc 的结果。
    async def fake_unique(**kwargs):
        calls.append(1)
        n = len(calls)
        return (
            [
                {
                    "index": 1,
                    "source_type": "kb",
                    "title": "T",
                    "document_id": f"d-{n}",
                    "chunk_id": n,
                    "available": True,
                    "usage": "retrieved",
                }
            ],
            ["text"],
            {"candidates": 1, "degraded": None},
            None,
        )

    calls.clear()
    monkeypatch.setattr("src.isla.retrieval.retrieve_once", fake_unique)
    citations, _texts, trace, _degraded = asyncio.run(
        retrieve_with_policy(
            llm_service=_FakeLLM(),
            document_service=_FakeDocs(),
            relation_db=SimpleNamespace(),
            relation_docs=_FakeRelationDocs(),
            message="研究一下这个主题",
            history=[],
            intent="research",
            sources=[{"database_name": "kb", "collection_name": "c"}],
            max_rounds=2,
            budget_seconds=10,
        )
    )
    assert len(calls) == 2
    assert len(citations) == 2
    assert trace["rounds"] == 2
