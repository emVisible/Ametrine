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


def int_ids_filter_expr(field: str, values: list[int], *, negate: bool = False) -> str | None:
    if not values:
        return None
    cleaned: list[int] = []
    seen: set[int] = set()
    for raw in values:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if value in seen:
            continue
        seen.add(value)
        cleaned.append(value)
    if not cleaned:
        return None
    op = "not in" if negate else "in"
    return f"{field} {op} [{', '.join(str(item) for item in cleaned)}]"


def chunk_filter_expr(
    doc_ids: list[str] | None,
    *,
    denied_chunk_ids: list[int] | None = None,
    extra_chunk_ids: list[int] | None = None,
) -> str | None:
    """文档 + 分块级 ACL 下推表达式：复用既有 doc_id/chunk_id 标量字段。

    doc_ids=None 表示文档级不受限；chunk 级仍可能排除独立受限分块或额外放行
    显式授权的分块（即使其文档整体不可读）。空文档列表且无额外分块 → ""（无结果）。
    """
    doc_id = doc_ids_filter_expr(doc_ids)
    denied = int_ids_filter_expr("chunk_id", denied_chunk_ids or [], negate=True)
    extra = int_ids_filter_expr("chunk_id", extra_chunk_ids or [], negate=False)
    if doc_id is None:
        # 所有文档都允许：额外分块无需 OR；只需排除受限独立分块
        return denied
    if doc_id == "":
        # 没有任何可读文档：只有显式授权的分块可命中
        return extra if extra is not None else ""
    parts = doc_id
    if denied is not None:
        parts = f"({parts} and {denied})"
    if extra is not None:
        parts = f"{parts} or {extra}"
    return parts


async def build_source_filters(
    permission_service,
    user_id: int,
    pairs: list[tuple[str, str]],
) -> dict[tuple[str, str], str]:
    """只返回需要下推的源→表达式；未受限的源不入表（None 表示不过滤）。"""
    filters: dict[tuple[str, str], str] = {}
    for database_name, collection_name in pairs:
        builder = getattr(permission_service, "chunk_filter_for_source", None)
        if callable(builder):
            expr = await builder(user_id, database_name, collection_name)
        else:
            allowed = await permission_service.allowed_document_ids_for_source(
                user_id, database_name, collection_name
            )
            expr = doc_ids_filter_expr(allowed)
        if expr is not None:
            filters[(database_name, collection_name)] = expr
    return filters
