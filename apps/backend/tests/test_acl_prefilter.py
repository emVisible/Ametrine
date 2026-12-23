"""向量检索前的 doc_id ACL 表达式下推测试（不连 Milvus）。"""

from __future__ import annotations

import asyncio

from src.vector.documents.acl import build_source_filters, doc_ids_filter_expr
from src.vector.documents.service import DocumentService


def test_doc_ids_filter_expr_variants_and_escaping():
    assert doc_ids_filter_expr(None) is None
    assert doc_ids_filter_expr([]) == ""
    assert (
        doc_ids_filter_expr(["doc-a", 'doc"b'])
        == 'doc_id in ["doc-a", "doc\\"b"]'
    )


def test_build_source_filters_only_restricted_sources():
    class Perm:
        def __init__(self):
            self.allowed = {
                ("kb1", "c1"): ["d1"],
                ("kb2", "c2"): None,
                ("kb3", "c3"): [],
            }

        async def allowed_document_ids_for_source(self, user_id, db, col):
            return self.allowed[(db, col)]

    filters = asyncio.run(
        build_source_filters(
            Perm(), 7, [("kb1", "c1"), ("kb2", "c2"), ("kb3", "c3")]
        )
    )
    assert filters == {
        ("kb1", "c1"): 'doc_id in ["d1"]',
        ("kb3", "c3"): "",
    }


def test_search_with_vector_passes_filter_and_short_circuits_empty():
    calls = []

    class FakeMilvus:
        def has_collection(self, collection_name):
            return True

        def load_collection(self, collection_name):
            calls.append(("load", collection_name))

        def search(self, **kwargs):
            calls.append(("search", kwargs))
            return [[{"entity": {"doc_id": "d1", "chunk_id": 1}}]]

    svc = DocumentService(
        milvus_service=FakeMilvus(), relation_service=None, llm_service=None
    )
    # 空允许集：不触发 Milvus 搜索
    assert svc._search_with_vector("col", [0.1], 5, filter_expr="") == []
    assert not any(kind == "search" for kind, _ in calls)

    hits = svc._search_with_vector(
        "col", [0.1], 5, filter_expr='doc_id in ["d1"]'
    )
    assert hits and hits[0]["entity"]["doc_id"] == "d1"
    search_call = [payload for kind, payload in calls if kind == "search"][-1]
    assert search_call["filter"] == 'doc_id in ["d1"]'
    assert search_call["limit"] == 5

    # 未受限来源不传 filter 键
    calls.clear()
    svc._search_with_vector("col", [0.1], 5, filter_expr=None)
    search_call = [payload for kind, payload in calls if kind == "search"][-1]
    assert "filter" not in search_call
