"""知识库去重：精确/归一化/分块哈希去重，以及近似重复/版本冲突候选。

原则：确定性的完全重复在写入前拒绝或跳过；近似重复只生成待审阅候选，
绝不自动删除、覆盖或停用已有文档。
"""

from __future__ import annotations

from difflib import SequenceMatcher
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import Document, DocumentChunk, KbReviewCandidate
from .versioning import chunk_content_hash, normalize_text


async def document_duplicate_info(
    db: AsyncSession,
    collection_id: int,
    *,
    sha256: str | None,
    normalized_hash: str | None,
    exclude_document_id=None,
) -> dict:
    """查询同一集合内/跨集合的文件哈希与归一化文本重复。"""
    same_exact = None
    same_norm = None
    if sha256:
        stmt = select(Document).where(
            Document.collection_id == collection_id,
            Document.meta["sha256"].astext == sha256,
        )
        if exclude_document_id is not None:
            stmt = stmt.where(Document.id != exclude_document_id)
        same_exact = (await db.execute(stmt.limit(1))).scalar_one_or_none()
    if normalized_hash:
        stmt = select(Document).where(
            Document.collection_id == collection_id,
            Document.normalized_hash == normalized_hash,
        )
        if exclude_document_id is not None:
            stmt = stmt.where(Document.id != exclude_document_id)
        same_norm = (await db.execute(stmt.limit(1))).scalar_one_or_none()

    cross: list[Document] = []
    if sha256 or normalized_hash:
        predicates = []
        if sha256:
            predicates.append(Document.meta["sha256"].astext == sha256)
        if normalized_hash:
            predicates.append(Document.normalized_hash == normalized_hash)
        from sqlalchemy import or_  # noqa: PLC0415

        stmt = (
            select(Document)
            .where(Document.collection_id != collection_id, or_(*predicates))
            .limit(5)
        )
        cross = list((await db.execute(stmt)).scalars().all())
    return {
        "same_collection_exact": same_exact,
        "same_collection_normalized": same_norm,
        "cross_collection": cross,
    }


async def existing_chunk_hashes(
    db: AsyncSession,
    collection_id: int,
    *,
    exclude_group: str | None = None,
    exclude_document_id=None,
) -> set[str]:
    """集合内当前参与检索的分块内容哈希；同版本组的新版本不互相去重。"""
    stmt = (
        select(DocumentChunk.content_hash)
        .join(Document, Document.id == DocumentChunk.doc_id)
        .where(
            Document.collection_id == collection_id,
            Document.status == "active",
            DocumentChunk.enabled.is_(True),
            DocumentChunk.content_hash.is_not(None),
        )
    )
    if exclude_group:
        stmt = stmt.where(Document.doc_group_id != exclude_group)
    if exclude_document_id is not None:
        stmt = stmt.where(Document.id != exclude_document_id)
    rows = (await db.execute(stmt)).all()
    return {str(row[0]) for row in rows if row[0]}


def dedupe_chunks(
    chunks: list, existing_hashes: set[str] | None = None
) -> tuple[list, list[str], int]:
    """按归一化空白后的分块内容哈希去重；保留首次出现顺序。

    返回 (唯一分块, 对应哈希列表, 被跳过的重复块数)。
    """
    seen = set(existing_hashes or ())
    unique: list = []
    hashes: list[str] = []
    skipped = 0
    for chunk in chunks:
        digest = chunk_content_hash(getattr(chunk, "page_content", ""))
        if digest in seen:
            skipped += 1
            continue
        seen.add(digest)
        unique.append(chunk)
        hashes.append(digest)
    return unique, hashes, skipped


async def detect_near_duplicates(
    db: AsyncSession,
    collection_id: int,
    chunks: list,
    *,
    exclude_document_id=None,
    exclude_group: str | None = None,
    threshold: float = 0.82,
    limit: int = 3,
) -> list[dict]:
    """以归一化正文相似度 + 分块重合率识别近似重复/冲突候选。"""
    new_text = normalize_text("\n".join(c.page_content for c in chunks))
    if not new_text:
        return []
    new_hashes = {chunk_content_hash(c.page_content) for c in chunks}
    stmt = (
        select(Document)
        .where(
            Document.collection_id == collection_id,
            Document.status == "active",
        )
        .order_by(Document.created_at.desc())
        .limit(200)
    )
    if exclude_document_id is not None:
        stmt = stmt.where(Document.id != exclude_document_id)
    docs = list((await db.execute(stmt)).scalars().all())
    if not docs:
        return []
    doc_ids = [doc.id for doc in docs]
    rows = (
        await db.execute(
            select(DocumentChunk.doc_id, DocumentChunk.content).where(
                DocumentChunk.doc_id.in_(doc_ids),
                DocumentChunk.enabled.is_(True),
            )
        )
    ).all()
    by_doc: dict = {}
    for doc_id, content in rows:
        by_doc.setdefault(doc_id, []).append(content or "")

    scored: list[dict] = []
    for doc in docs:
        contents = by_doc.get(doc.id) or []
        if not contents:
            continue
        old_text = normalize_text("\n".join(contents))
        if not old_text:
            continue
        text_sim = SequenceMatcher(
            None, new_text[:20000], old_text[:20000], autojunk=False
        ).ratio()
        old_hashes = {chunk_content_hash(c) for c in contents}
        chunk_sim = (
            len(new_hashes & old_hashes) / max(1, len(new_hashes | old_hashes))
            if old_hashes and new_hashes
            else 0.0
        )
        score = round(max(text_sim, chunk_sim), 4)
        if score >= threshold:
            scored.append(
                {
                    "matched_document_id": str(doc.id),
                    "matched_title": doc.title,
                    "score": score,
                    "similarity": round(text_sim, 4),
                    "chunk_overlap": round(chunk_sim, 4),
                    "same_group": bool(
                        exclude_group
                        and (doc.doc_group_id or str(doc.id)) == exclude_group
                    ),
                }
            )
    scored.sort(key=lambda item: item["score"], reverse=True)
    return scored[:limit]


async def record_review_candidates(
    db: AsyncSession,
    *,
    collection_id: int,
    document_id,
    tenant_id: int | None,
    user_id: int | None,
    candidates: list[dict],
    new_title: str = "",
) -> list[KbReviewCandidate]:
    """把近似重复/冲突写成待审阅候选；同一对文档已有 pending 时不重复写。"""
    created: list[KbReviewCandidate] = []
    for item in candidates:
        matched_id = item.get("matched_document_id")
        if not matched_id:
            continue
        kind = "version_conflict" if item.get("same_group") else "near_duplicate"
        existing = (
            await db.execute(
                select(KbReviewCandidate).where(
                    KbReviewCandidate.collection_id == collection_id,
                    KbReviewCandidate.document_id == document_id,
                    KbReviewCandidate.matched_document_id == matched_id,
                    KbReviewCandidate.kind == kind,
                    KbReviewCandidate.status == "pending",
                ).limit(1)
            )
        ).scalar_one_or_none()
        if existing is not None:
            continue
        row = KbReviewCandidate(
            id=uuid4().hex[:32],
            tenant_id=tenant_id,
            user_id=user_id,
            collection_id=collection_id,
            document_id=document_id,
            matched_document_id=matched_id,
            kind=kind,
            score=item.get("score"),
            status="pending",
            detail={
                **item,
                "new_title": new_title,
            },
        )
        db.add(row)
        created.append(row)
    if created:
        await db.commit()
    return created


async def backfill_document_hashes(db: AsyncSession, *, limit: int = 500) -> dict:
    """为旧文档/旧分块回填 normalized_hash 与 content_hash（幂等）。"""
    docs = list(
        (
            await db.execute(
                select(Document)
                .where(Document.normalized_hash.is_(None), Document.chunks.any())
                .limit(limit)
            )
        ).scalars().all()
    )
    doc_updated = 0
    chunk_updated = 0
    from .versioning import normalized_text_hash  # noqa: PLC0415

    for doc in docs:
        chunks = list(
            (
                await db.execute(
                    select(DocumentChunk).where(DocumentChunk.doc_id == doc.id)
                )
            ).scalars().all()
        )
        if not chunks:
            continue
        for chunk in chunks:
            if not chunk.content_hash:
                chunk.content_hash = chunk_content_hash(chunk.content)
                chunk_updated += 1
        doc.normalized_hash = normalized_text_hash(
            "\n".join(chunk.content or "" for chunk in chunks)
        )
        doc_updated += 1
    if doc_updated or chunk_updated:
        await db.commit()
    return {
        "documents_updated": doc_updated,
        "chunks_updated": chunk_updated,
        "remaining": 0 if len(docs) < limit else None,
    }
