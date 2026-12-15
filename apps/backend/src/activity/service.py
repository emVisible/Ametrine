"""活动脊的写入与读取。

写入永远用独立 session：聊天/构建的数据流可能正持有请求 session，活动记录失败
不能把主流程一起带走；读取才用请求 session 分页。
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.client import async_session
from src.middleware.logger import config_logger
from src.models import ActivityEvent, User


def _truncate(text: str, limit: int = 240) -> str:
    clean = " ".join((text or "").split())
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


def _actor(user: Optional[User]) -> str:
    return getattr(user, "name", "") or ""


async def record(
    *,
    user: Optional[User] = None,
    user_id: Optional[int] = None,
    tenant_id: Optional[int] = None,
    kind: str,
    summary: str,
    actor: Optional[str] = None,
    conversation_id: Optional[str] = None,
    session_id: Optional[str] = None,
    ref_id: Optional[str] = None,
    payload: Optional[dict] = None,
    occurred_at: Optional[datetime] = None,
) -> None:
    """写一条活动。任何异常只记日志，不影响调用方的业务事务。"""
    uid = user_id if user_id is not None else getattr(user, "id", None)
    if not uid:
        return
    row = ActivityEvent(
        tenant_id=tenant_id if tenant_id is not None else getattr(user, "tenant_id", None),
        user_id=int(uid),
        kind=kind,
        actor=actor if actor is not None else _actor(user),
        summary=_truncate(summary),
        conversation_id=str(conversation_id)[:64] if conversation_id else None,
        session_id=str(session_id)[:64] if session_id else None,
        ref_id=str(ref_id)[:64] if ref_id else None,
        payload=payload or {},
        occurred_at=occurred_at or datetime.now(timezone.utc),
    )
    try:
        async with async_session() as session:
            session.add(row)
            await session.commit()
    except Exception as exc:  # noqa: BLE001
        config_logger.warning("activity record failed (%s): %s", kind, exc)


async def record_chat(
    *,
    user: Optional[User],
    mode: str,
    prompt: str,
    conversation_id: Optional[str],
    message_id: Optional[str] = None,
    model: Optional[str] = None,
    references: Optional[list] = None,
    status: str = "done",
    extra: Optional[dict] = None,
) -> None:
    refs = references or []
    titles = []
    for item in refs[:5]:
        if isinstance(item, dict):
            title = item.get("title") or item.get("document") or item.get("source")
            if title:
                titles.append(str(title)[:80])
    await record(
        user=user,
        kind="retrieval" if mode == "rag" else "chat",
        summary=prompt,
        conversation_id=conversation_id,
        ref_id=message_id,
        payload={
            "mode": mode,
            "model": model or "",
            "references": len(refs),
            "titles": titles,
            "status": status,
            **(extra or {}),
        },
    )


def _local_day_bounds(day: Optional[date] = None) -> tuple[datetime, datetime]:
    """按服务器本地时区切日；活动时间线是给人看的，不是 UTC 账本。"""
    target = day or datetime.now().astimezone().date()
    start = datetime.combine(target, time.min).astimezone()
    return start.astimezone(timezone.utc), (start + timedelta(days=1)).astimezone(timezone.utc)


def serialize(row: ActivityEvent) -> dict:
    return {
        "id": row.id,
        "kind": row.kind,
        "actor": row.actor,
        "summary": row.summary,
        "conversation_id": row.conversation_id,
        "session_id": row.session_id,
        "ref_id": row.ref_id,
        "payload": row.payload or {},
        "occurred_at": row.occurred_at.isoformat() if row.occurred_at else None,
    }


class ActivityService:
    def __init__(self, relation_db: AsyncSession):
        self.relation_db = relation_db

    async def list(
        self,
        user: User,
        *,
        limit: int = 50,
        before_id: Optional[int] = None,
        kind: Optional[str] = None,
        include_all_users: bool = False,
    ) -> list[dict]:
        query = select(ActivityEvent).order_by(ActivityEvent.id.desc()).limit(limit)
        if not include_all_users:
            query = query.where(ActivityEvent.user_id == user.id)
        if before_id:
            query = query.where(ActivityEvent.id < before_id)
        if kind:
            query = query.where(ActivityEvent.kind == kind)
        rows = (await self.relation_db.execute(query)).scalars().all()
        return [serialize(row) for row in rows]

    async def today(self, user: User, day: Optional[date] = None) -> dict:
        start, end = _local_day_bounds(day)
        rows = (
            await self.relation_db.execute(
                select(ActivityEvent)
                .where(
                    ActivityEvent.user_id == user.id,
                    ActivityEvent.occurred_at >= start,
                    ActivityEvent.occurred_at < end,
                )
                .order_by(ActivityEvent.id.desc())
                .limit(200)
            )
        ).scalars().all()
        counts: dict[str, int] = {}
        for row in rows:
            counts[row.kind] = counts.get(row.kind, 0) + 1
        return {
            "date": (day or datetime.now().astimezone().date()).isoformat(),
            "counts": counts,
            "total": len(rows),
            "items": [serialize(row) for row in rows],
        }

    async def summary(self, user: User, *, days: int = 7) -> dict:
        since = datetime.now(timezone.utc) - timedelta(days=days)
        rows = (
            await self.relation_db.execute(
                select(ActivityEvent.kind, func.count(ActivityEvent.id))
                .where(ActivityEvent.user_id == user.id, ActivityEvent.occurred_at >= since)
                .group_by(ActivityEvent.kind)
            )
        ).all()
        return {"days": days, "counts": {kind: count for kind, count in rows}}
