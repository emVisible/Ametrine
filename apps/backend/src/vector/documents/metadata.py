"""Milvus 集合 v2 的文档治理标量字段：写入与过滤表达式的唯一口径。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from src.relation.documents.versioning import ensure_aware

VECTOR_METADATA_FIELDS = (
    "doc_group_id",
    "doc_status",
    "valid_from",
    "valid_to",
    "domain",
    "language",
)


def _epoch(value: Any) -> int:
    aware = ensure_aware(value)
    return int(aware.timestamp()) if aware is not None else 0


def document_vector_fields(document: Any) -> dict[str, Any]:
    return {
        "doc_group_id": str(getattr(document, "doc_group_id", "") or "")[:64],
        "doc_status": str(getattr(document, "status", "active") or "active")[:16],
        "valid_from": _epoch(getattr(document, "valid_from", None)),
        "valid_to": _epoch(getattr(document, "valid_to", None)),
        "domain": str(getattr(document, "domain", "") or "")[:64],
        "language": str(getattr(document, "language", "") or "")[:16],
    }


def apply_document_vector_fields(
    item: dict[str, Any], document: Any, available: set[str]
) -> None:
    values = document_vector_fields(document)
    for key, value in values.items():
        if key in available:
            item[key] = value


def _quote(value: str) -> str:
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def metadata_filter_expr(
    available: set[str],
    *,
    now: datetime | None = None,
    status: str | None = "active",
    domain: str | None = None,
    language: str | None = None,
    valid_at: datetime | None = None,
) -> str | None:
    """当集合具备 v2 标量字段时，构造 Milvus 过滤表达式；旧集合返回 None。"""
    clauses: list[str] = []
    if "doc_status" in available and status:
        clauses.append(f"doc_status == {_quote(status)}")
    if "doc_group_id" in available and domain is None and language is None:
        # 仅用于确认字段存在性，不改变默认过滤语义。
        pass
    if "domain" in available and domain:
        clauses.append(f"domain == {_quote(domain)}")
    if "language" in available and language:
        clauses.append(f"language == {_quote(language)}")
    if status == "active":
        if "valid_from" in available:
            moment = int((ensure_aware(now or datetime.now(timezone.utc))).timestamp())
            clauses.append(f"(valid_from == 0 or valid_from <= {moment})")
        if "valid_to" in available:
            moment = int((ensure_aware(valid_at or now or datetime.now(timezone.utc))).timestamp())
            clauses.append(f"(valid_to == 0 or valid_to > {moment})")
    return " and ".join(clauses) if clauses else None
