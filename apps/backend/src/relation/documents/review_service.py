"""重复/版本冲突审阅的领域动作：状态迁移、唯一 active 约束兼容与审计。"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import Document, KbReviewCandidate, PluginAudit

_ACTION_STATUS = {
    "ignore": "ignored",
    "merge": "merged",
    "supersede": "superseded",
}


async def resolve_review_candidate(
    db: AsyncSession,
    row: KbReviewCandidate,
    *,
    action: str,
    note: str | None,
    actor_id: int | None,
    actor_name: str,
    tenant_id: int | None = None,
) -> KbReviewCandidate:
    """幂等处理审阅候选；不物理删除文档，只做可追溯状态迁移。"""
    target_status = _ACTION_STATUS.get(action)
    if target_status is None:
        raise HTTPException(status_code=422, detail=f"不支持的审阅动作：{action}")
    if row.status == target_status:
        return row
    if row.status != "pending":
        raise HTTPException(status_code=409, detail=f"审阅候选已处理为 {row.status}")

    doc = await db.get(Document, row.document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    matched = (
        await db.get(Document, row.matched_document_id)
        if row.matched_document_id
        else None
    )
    now = datetime.now(timezone.utc)
    if action == "merge":
        if matched is None:
            raise HTTPException(status_code=409, detail="合并候选缺少匹配文档")
        doc.status = "archived"
        doc.superseded_by = str(matched.id)
        doc.meta = {
            **(doc.meta or {}),
            "merged_into": str(matched.id),
            "merged_at": now.isoformat(),
            "merge_note": note,
        }
        if doc.valid_to is None or doc.valid_to > now:
            doc.valid_to = now
    elif action == "supersede":
        if matched is None:
            raise HTTPException(status_code=409, detail="替代候选缺少被替代文档")
        group = matched.doc_group_id or str(matched.id)
        matched.doc_group_id = group
        doc.doc_group_id = group
        doc.supersedes_id = str(matched.id)
        matched.status = "superseded"
        matched.superseded_by = str(doc.id)
        if matched.valid_to is None or matched.valid_to > now:
            matched.valid_to = now
        # 先把被替代文档的 superseded 状态落库，避免撞同组唯一 active 约束
        await db.flush()
        doc.status = "active"
        doc.superseded_by = None
        if doc.valid_to is not None and doc.valid_to <= now:
            doc.valid_to = None

    row.status = target_status
    row.detail = {
        **(row.detail or {}),
        "resolution": action,
        "note": note,
        "resolved_by": actor_name,
    }
    db.add(
        PluginAudit(
            tenant_id=tenant_id if tenant_id is not None else row.tenant_id,
            user_id=actor_id,
            profile="kb-review",
            action=f"resolve_{action}",
            target=str(row.id)[:255],
            status="ok",
            detail={
                "document_id": str(row.document_id),
                "matched_document_id": str(row.matched_document_id)
                if row.matched_document_id
                else None,
                "note": note,
            },
        )
    )
    await db.commit()
    await db.refresh(row)
    return row
