"""Mobile device-token memory APIs (same Memory Core, mobile-safe projections)."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from src.personal import pipeline
from src.personal.companions import (
    COMPANION_COLORS,
    get_companion,
    list_companions,
    normalize_companion_id,
    serialize_companion,
)
from src.personal.erase import erase_memory_item
from src.personal.projection import MemoryProjection, item_to_dict
from src.personal.retrieval import digest_for_user
from src.personal.service import PersonalService
from src.personal.sync import MemorySyncService
from src.user.preferences import user_memory_preferences

from .auth import MobileContext


class MobileRememberIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=4000)
    memory_type: Optional[str] = Field(None, max_length=24)
    space: Optional[str] = Field(None, max_length=64)
    companion: Optional[str] = Field(None, max_length=32)


class MobileCandidateAcceptIn(BaseModel):
    text: Optional[str] = Field(None, min_length=1, max_length=4000)


class MobileConflictResolveIn(BaseModel):
    action: str = Field(..., max_length=32)
    note: str = Field("", max_length=500)


class MobileFeedbackIn(BaseModel):
    signal: str = Field(..., max_length=16)
    note: str = Field("", max_length=500)


class MobileEraseIn(BaseModel):
    confirm: bool = False
    reason: str = Field("", max_length=200)


_ITEM_KEYS = (
    "id", "space", "memory_type", "status", "review_status", "origin",
    "title", "text", "summary", "evidence", "entity_key", "confidence",
    "importance", "pinned", "certified", "auto_accept_at", "observed_at",
    "created_at", "updated_at", "valid_from", "valid_until", "supersedes_id",
    "superseded_by_id", "conflict_group", "conflict_note", "use_count",
    "cited_count",
)


def _item_view(data: dict[str, Any]) -> dict[str, Any]:
    return {key: data.get(key) for key in _ITEM_KEYS if key in data}


async def _tenant_or_none(db: AsyncSession, ctx: MobileContext) -> int | None:
    try:
        return await PersonalService(db).tenant_id(ctx.user)
    except HTTPException:
        return None


async def _tenant(db: AsyncSession, ctx: MobileContext) -> int:
    tid = await _tenant_or_none(db, ctx)
    if tid is None:
        raise HTTPException(status_code=400, detail="当前账号没有可用的个人记忆空间")
    return tid


async def _companion_id(
    db: AsyncSession, tenant_id: int, raw: str | None, *, allow_archived: bool = True
) -> str:
    cid = normalize_companion_id(raw)
    row = await get_companion(db, tenant_id, cid, allow_archived=allow_archived)
    return row.companion_id


async def companions(db: AsyncSession, ctx: MobileContext) -> dict[str, Any]:
    tid = await _tenant_or_none(db, ctx)
    if tid is None:
        return {
            "items": [{
                "id": "amy", "name": "Amy", "tagline": "", "color": "rose",
                "space": "relationship:amy", "is_default": True, "archived": False,
            }],
            "colors": list(COMPANION_COLORS),
            "default_id": "amy",
        }
    rows = await list_companions(db, tid)
    return {
        "items": [serialize_companion(row) for row in rows],
        "colors": list(COMPANION_COLORS),
        "default_id": "amy",
    }


async def digest(
    db: AsyncSession, ctx: MobileContext, *, companion: str | None = "amy"
) -> dict[str, Any]:
    tid = await _tenant_or_none(db, ctx)
    if tid is None:
        return {"items": [], "version": "empty", "chars": 0}
    cid = await _companion_id(db, tid, companion)
    pack = await digest_for_user(db, ctx.user, companion_id=cid)
    return {
        "items": [_item_view(it) for it in pack.get("items") or []],
        "version": pack.get("version") or "empty",
        "chars": int(pack.get("chars") or 0),
    }


async def timeline(
    db: AsyncSession, ctx: MobileContext, *, companion: str | None = "amy", limit: int = 100
) -> dict[str, Any]:
    tid = await _tenant_or_none(db, ctx)
    if tid is None:
        return {"items": [], "total": 0}
    cid = await _companion_id(db, tid, companion)
    pack = await MemoryProjection(db).timeline(
        tid, space=f"relationship:{cid}", limit=limit
    )
    return {
        "items": [_item_view(it) for it in pack.get("items") or []],
        "total": int(pack.get("total") or len(pack.get("items") or [])),
    }


async def items(
    db: AsyncSession,
    ctx: MobileContext,
    *,
    status: str | None = None,
    space: str | None = None,
    memory_type: str | None = None,
    q: str = "",
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    tid = await _tenant_or_none(db, ctx)
    if tid is None:
        return {"items": [], "total": 0}
    pack = await MemoryProjection(db).list_items(
        tid, status=status, space=space, memory_type=memory_type,
        q=q, limit=min(int(limit), 200), offset=max(0, int(offset)),
    )
    return {
        "items": [_item_view(it) for it in pack.get("items") or []],
        "total": int(pack.get("total") or 0),
    }


async def remember(
    db: AsyncSession, ctx: MobileContext, body: MobileRememberIn
) -> dict[str, Any]:
    tid = await _tenant(db, ctx)
    if body.companion:
        companion = await get_companion(db, tid, body.companion, allow_archived=False)
        cid = companion.companion_id
    else:
        cid = "amy"
    projection = MemoryProjection(db)
    actor = await projection.actor_name(ctx.user, tid)
    mtype = body.memory_type or pipeline.guess_memory_type(body.text)
    space = body.space or pipeline.guess_space(mtype, body.text, cid)
    row = await projection.remember(
        tid,
        actor=actor,
        text=body.text,
        memory_type=mtype,
        space=space,
        evidence=[{
            "source_kind": "explicit",
            "source_id": f"mobile:{ctx.device.id}",
            "quote": body.text[:1000],
        }],
        summary=body.text[:160],
    )
    return {"item": _item_view(item_to_dict(row, public_evidence=True)), "message": "已记住"}


async def accept_candidate(
    db: AsyncSession, ctx: MobileContext, item_id: str, body: MobileCandidateAcceptIn | None
) -> dict[str, Any]:
    tid = await _tenant(db, ctx)
    projection = MemoryProjection(db)
    actor = await projection.actor_name(ctx.user, tid)
    row = await projection.accept_candidate(
        tid, item_id, actor=actor, text=body.text if body else None
    )
    return {"item": _item_view(item_to_dict(row, public_evidence=True)), "message": "已收录"}


async def reject_candidate(
    db: AsyncSession, ctx: MobileContext, item_id: str
) -> dict[str, Any]:
    tid = await _tenant(db, ctx)
    projection = MemoryProjection(db)
    actor = await projection.actor_name(ctx.user, tid)
    row = await projection.reject_candidate(tid, item_id, actor=actor)
    return {"item": _item_view(item_to_dict(row, public_evidence=True)), "message": "已拒绝"}


async def conflicts(db: AsyncSession, ctx: MobileContext) -> dict[str, Any]:
    tid = await _tenant_or_none(db, ctx)
    if tid is None:
        return {"conflicts": []}
    groups = await MemoryProjection(db).list_conflicts(tid)
    return {"conflicts": [
        {"id": g["id"], "items": [_item_view(it) for it in g.get("items") or []]}
        for g in groups
    ]}


async def resolve_conflict(
    db: AsyncSession, ctx: MobileContext, conflict_id: str, body: MobileConflictResolveIn
) -> dict[str, Any]:
    tid = await _tenant(db, ctx)
    projection = MemoryProjection(db)
    actor = await projection.actor_name(ctx.user, tid)
    result = await projection.resolve_conflict(
        tid, conflict_id, actor=actor, action=body.action, note=body.note
    )
    return {"ok": True, "active_ids": result.get("active_ids") or [], "action": body.action}


async def feedback(
    db: AsyncSession, ctx: MobileContext, item_id: str, body: MobileFeedbackIn
) -> dict[str, Any]:
    tid = await _tenant(db, ctx)
    projection = MemoryProjection(db)
    actor = await projection.actor_name(ctx.user, tid)
    row = await projection.feedback(
        tid, item_id, user_id=ctx.user.id, actor=actor,
        signal=body.signal, note=body.note, source_kind="mobile",
        source_id=str(ctx.device.id),
    )
    return {"item": _item_view(item_to_dict(row, public_evidence=True)), "ok": True}


async def withhold(db: AsyncSession, ctx: MobileContext, item_id: str) -> dict[str, Any]:
    tid = await _tenant(db, ctx)
    projection = MemoryProjection(db)
    actor = await projection.actor_name(ctx.user, tid)
    row = await projection.withhold(tid, item_id, actor=actor)
    return {"item": _item_view(item_to_dict(row, public_evidence=True)), "message": "已暂时不提及"}


async def restore_withheld(db: AsyncSession, ctx: MobileContext, item_id: str) -> dict[str, Any]:
    tid = await _tenant(db, ctx)
    projection = MemoryProjection(db)
    actor = await projection.actor_name(ctx.user, tid)
    row = await projection.restore_withheld(tid, item_id, actor=actor)
    return {"item": _item_view(item_to_dict(row, public_evidence=True)), "message": "已恢复"}


async def forget(
    db: AsyncSession, ctx: MobileContext, item_id: str, reason: str = "用户忘记"
) -> dict[str, Any]:
    tid = await _tenant(db, ctx)
    projection = MemoryProjection(db)
    actor = await projection.actor_name(ctx.user, tid)
    row = await projection.forget(tid, item_id, actor=actor, reason=reason[:200])
    return {"item": _item_view(item_to_dict(row, public_evidence=True)), "message": "已忘记"}


async def erase(
    db: AsyncSession, ctx: MobileContext, item_id: str, body: MobileEraseIn
) -> dict[str, Any]:
    tid = await _tenant(db, ctx)
    result = await erase_memory_item(
        db, user=ctx.user, tenant_id=tid, item_id=item_id,
        confirm=body.confirm, reason=body.reason,
    )
    result.pop("changes", None)
    return result


async def sync(
    db: AsyncSession,
    ctx: MobileContext,
    *,
    cursor: str | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    tid = await _tenant_or_none(db, ctx)
    if tid is None:
        return {
            "cursor": "v1:0:-",
            "full": True,
            "resync_required": False,
            "has_more": False,
            "truncated": False,
            "items": [],
            "deleted": [],
            "events": [],
            "head_seq": 0,
            "server_time": None,
        }
    return await MemorySyncService(db).sync(tid, cursor=cursor, limit=limit)
