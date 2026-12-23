"""向量检索的文档级 ACL 下推表达式（复用 Milvus 既有 doc_id 标量字段）。"""

from __future__ import annotations


def doc_ids_filter_expr(doc_ids: list[str] | None) -> str | None:
    """None = 不过滤；空列表 = 没有任何可召回文档；否则生成 Milvus 布尔表达式。"""
    if doc_ids is None:
        return None
    if not doc_ids:
        return ""
    quoted = []
    for doc_id in doc_ids:
        escaped = str(doc_id).replace("\\", "\\\\").replace('"', '\\"')
        quoted.append(f'"{escaped}"')
    return f"doc_id in [{', '.join(quoted)}]"


async def build_source_filters(
    permission_service,
    user_id: int,
    pairs: list[tuple[str, str]],
) -> dict[tuple[str, str], str]:
    """只返回需要下推的源→表达式；未受限的源不入表（None 表示不过滤）。"""
    filters: dict[tuple[str, str], str] = {}
    for database_name, collection_name in pairs:
        allowed = await permission_service.allowed_document_ids_for_source(
            user_id, database_name, collection_name
        )
        expr = doc_ids_filter_expr(allowed)
        if expr is not None:
            filters[(database_name, collection_name)] = expr
    return filters
