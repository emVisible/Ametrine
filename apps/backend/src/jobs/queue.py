"""DB job 原语：租约领取、失败重试/终态、stale running 恢复。

表结构保持各业务模型原样（PaProjectJob 等）；调用方提供模型与字段名。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Optional, Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


async def claim_one(
    db: AsyncSession,
    model: Any,
    *,
    now: Optional[datetime] = None,
    filters: Iterable[Any] = (),
    status_pending: str = "pending",
    status_running: str = "running",
    status_field: str = "status",
    available_field: str = "available_at",
    lock_field: str = "locked_at",
    attempts_field: str = "attempts",
    order_fields: Optional[Sequence[Any]] = None,
) -> Any | None:
    """用 FOR UPDATE SKIP LOCKED 领取一条到期 pending 作业并转 running。"""
    moment = now or _now()
    stmt = (
        select(model)
        .where(
            getattr(model, status_field) == status_pending,
            getattr(model, available_field) <= moment,
            *list(filters),
        )
        .order_by(*(order_fields or (model.created_at.asc(), model.id.asc())))
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    row = (await db.execute(stmt)).scalar_one_or_none()
    if row is None:
        return None
    setattr(row, status_field, status_running)
    attempts_col = getattr(model, attempts_field)
    setattr(row, attempts_field, int(getattr(row, attempts_field) or 0) + 1)
    setattr(row, lock_field, moment)
    await db.commit()
    await db.refresh(row)
    return row


async def fail_row(
    db: AsyncSession,
    model: Any,
    row: Any,
    error: Exception | str,
    *,
    now: Optional[datetime] = None,
    backoff_fn: Optional[Callable[[int], int]] = None,
    retry_status: str = "pending",
    failed_status: str = "failed",
    status_field: str = "status",
    attempts_field: str = "attempts",
    max_attempts_field: str = "max_attempts",
    error_field: str = "last_error",
    available_field: str = "available_at",
    lock_field: str = "locked_at",
    finished_field: str = "finished_at",
    max_error_len: int = 2000,
) -> Any:
    """失败重试/终态：未达 max_attempts 回 pending+backoff，否则 failed+finished。"""
    moment = now or _now()
    attempts = int(getattr(row, attempts_field) or 0)
    max_attempts = int(getattr(row, max_attempts_field) or 3)
    setattr(row, error_field, f"{type(error).__name__}: {error}"[:max_error_len] if isinstance(error, Exception) else str(error)[:max_error_len])
    if attempts < max_attempts:
        setattr(row, status_field, retry_status)
        delay = int(backoff_fn(attempts)) if backoff_fn is not None else min(300, 5 * (2 ** max(0, attempts - 1)))
        setattr(row, available_field, moment + timedelta(seconds=max(0, delay)))
        setattr(row, lock_field, None)
    else:
        setattr(row, status_field, failed_status)
        setattr(row, finished_field, moment)
        setattr(row, lock_field, None)
    await db.commit()
    await db.refresh(row)
    return row


async def recover_stale(
    db: AsyncSession,
    model: Any,
    *,
    stale_seconds: int = 300,
    now: Optional[datetime] = None,
    status_field: str = "status",
    running_status: str = "running",
    pending_status: str = "pending",
    failed_status: str = "failed",
    lock_field: str = "locked_at",
    attempts_field: str = "attempts",
    max_attempts_field: str = "max_attempts",
    error_field: str = "last_error",
    available_field: str = "available_at",
    finished_field: str = "finished_at",
    stale_error: str = "启动恢复：超过最大重试次数",
) -> int:
    """恢复租约过期的 running 作业；返回处理条数。"""
    moment = now or _now()
    threshold = moment - timedelta(seconds=max(0, stale_seconds))
    rows = (
        await db.execute(
            select(model).where(getattr(model, status_field) == running_status)
        )
    ).scalars().all()
    recovered = 0
    for row in rows:
        locked = _aware(getattr(row, lock_field, None))
        if stale_seconds > 0 and locked is not None and locked > threshold:
            continue
        if int(getattr(row, attempts_field) or 0) >= int(getattr(row, max_attempts_field) or 3):
            setattr(row, status_field, failed_status)
            setattr(row, finished_field, moment)
            if not getattr(row, error_field, None):
                setattr(row, error_field, stale_error)
        else:
            setattr(row, status_field, pending_status)
            setattr(row, available_field, moment)
            setattr(row, lock_field, None)
        recovered += 1
    if recovered:
        await db.commit()
    return recovered


def complete_row(row: Any, *, now: Optional[datetime] = None) -> Any:
    moment = now or _now()
    row.status = "done"
    row.finished_at = moment
    row.last_error = None
    return row


def backlog_stats(rows: Iterable[Any], *, now: Optional[datetime] = None) -> dict[str, Any]:
    """给健康快照聚合状态计数与最老任务年龄。"""
    moment = now or _now()
    counts: dict[str, int] = {}
    oldest_age: int | None = None
    for row in rows:
        status = str(getattr(row, "status", "") or "")
        counts[status] = counts.get(status, 0) + 1
        created = _aware(getattr(row, "created_at", None)) or _aware(getattr(row, "available_at", None))
        if status in ("pending", "running") and created is not None:
            age = int(max(0, (moment - created).total_seconds()))
            if oldest_age is None or age > oldest_age:
                oldest_age = age
    return {
        "counts": counts,
        "pending": counts.get("pending", 0) + counts.get("running", 0),
        "failed": counts.get("failed", 0) + counts.get("dead", 0),
        "oldest_pending_age_seconds": oldest_age,
    }
