"""PA 事件写入口单点：任务时间线写入统一走这里（项目真相仍是 PaProjectLog）。"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import PaTaskEvent


async def append_task_event(
    db: AsyncSession,
    task_id: UUID,
    event_type: str,
    payload: dict[str, Any],
    *,
    commit: bool = True,
) -> PaTaskEvent:
    seq = int(
        (
            await db.execute(
                select(func.coalesce(func.max(PaTaskEvent.seq), 0)).where(
                    PaTaskEvent.task_id == task_id
                )
            )
        ).scalar_one()
    ) + 1
    row = PaTaskEvent(
        task_id=task_id,
        seq=seq,
        type=event_type[:64],
        payload=payload,
    )
    db.add(row)
    if commit:
        await db.commit()
        await db.refresh(row)
    return row
