"""知识库文档版本、元数据与去重使用的确定性辅助函数。"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import and_, or_

from src.models import Document

DOCUMENT_STATUSES = ("draft", "active", "superseded", "archived")
ACTIVE_STATUS = "active"


@dataclass(frozen=True)
class DocumentFilter:
    """检索/上下文统一的文档可见性过滤；默认只取当前有效版本。"""

    status: str | None = ACTIVE_STATUS
    as_of: datetime | str | None = None
    domain: str | None = None
    language: str | None = None
    doc_group_id: str | None = None


def normalize_status(value: str | None) -> str:
    name = str(value or "active").strip().lower()
    if name not in DOCUMENT_STATUSES:
        raise ValueError(f"不支持的文档状态：{value or '(空)'}")
    return name


def ensure_aware(value: datetime | str | None) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"时间格式不合法：{value}") from exc
    if not isinstance(value, datetime):
        raise ValueError("时间格式不合法")
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def normalize_text(text: str | None) -> str:
    """用于重复检测的确定性文本归一化，不改写原文内容。"""
    value = unicodedata.normalize("NFKC", str(text or "")).lower()
    value = re.sub(r"[\s\u3000]+", " ", value)
    return value.strip()


def normalized_text_hash(text: str | None) -> str:
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()


def chunk_content_hash(text: str | None) -> str:
    clean = " ".join(str(text or "").split())
    return hashlib.sha256(clean.encode("utf-8")).hexdigest()


def document_filter_clause(
    document_filter: DocumentFilter | None = None, now: datetime | None = None
):
    """SQLAlchemy 条件：按统一文档过滤规则筛选文档。"""
    filt = document_filter or DocumentFilter()
    moment = ensure_aware(filt.as_of) or ensure_aware(now) or datetime.now(timezone.utc)
    clauses = []
    status = normalize_status(filt.status) if filt.status else None
    # 默认/active 查询严格套有效期；显式历史查询（superseded/archived/all）或 as_of
    # 不能因为旧版本被写入 valid_to=替代时间就从历史视图里消失。
    if status == ACTIVE_STATUS:
        clauses.extend(
            [
                or_(Document.valid_from.is_(None), Document.valid_from <= moment),
                or_(Document.valid_to.is_(None), Document.valid_to > moment),
            ]
        )
    elif ensure_aware(filt.as_of) is not None:
        clauses.extend(
            [
                or_(Document.valid_from.is_(None), Document.valid_from <= moment),
                or_(Document.valid_to.is_(None), Document.valid_to > moment),
            ]
        )
    if status:
        clauses.append(Document.status == status)
    if filt.domain:
        clauses.append(Document.domain == str(filt.domain)[:64])
    if filt.language:
        clauses.append(Document.language == str(filt.language)[:16])
    if filt.doc_group_id:
        clauses.append(Document.doc_group_id == str(filt.doc_group_id)[:64])
    return and_(*clauses)


def active_document_clause(now: datetime | None = None):
    """SQLAlchemy 条件：当前有效文档（默认检索/注入口径）。"""
    return document_filter_clause(DocumentFilter(), now=now)


def document_is_active(document: Any, now: datetime | None = None) -> bool:
    if document is None:
        return False
    if str(getattr(document, "status", "active") or "active") != ACTIVE_STATUS:
        return False
    moment = ensure_aware(now) or datetime.now(timezone.utc)
    valid_from = ensure_aware(getattr(document, "valid_from", None))
    valid_to = ensure_aware(getattr(document, "valid_to", None))
    if valid_from is not None and valid_from > moment:
        return False
    if valid_to is not None and valid_to <= moment:
        return False
    return True


def version_snapshot(document: Any) -> dict[str, Any]:
    def _iso(value: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value, datetime):
            return ensure_aware(value).isoformat()
        return str(value)

    return {
        "doc_group_id": getattr(document, "doc_group_id", None),
        "version_label": getattr(document, "version_label", None),
        "status": getattr(document, "status", None) or ACTIVE_STATUS,
        "valid_from": _iso(getattr(document, "valid_from", None)),
        "valid_to": _iso(getattr(document, "valid_to", None)),
        "source_url": getattr(document, "source_url", None),
        "language": getattr(document, "language", None),
        "domain": getattr(document, "domain", None),
        "tags": list(getattr(document, "tags", None) or []),
        "normalized_hash": getattr(document, "normalized_hash", None),
        "superseded_by": getattr(document, "superseded_by", None),
        "supersedes_id": getattr(document, "supersedes_id", None),
    }
