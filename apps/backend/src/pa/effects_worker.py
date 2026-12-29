"""PaEffect outbox worker：把 task_input 等持久副作用真正投递到会话。

以前只入队没有生产消费者；现在由 lifespan 的 worker 注册表启动本循环。
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.middleware.logger import config_logger
from src.models import PaEffect

from .service import PaTaskService


def _now() -> datetime:
    return datetime.now(timezone.utc)


def effect_worker_interval() -> float:
    raw = os.environ.get("AMETRINE_PA_EFFECT_INTERVAL_SECONDS")
    if raw is None:
        return 1.0
    try:
        value = float(raw)
    except ValueError:
        return 1.0
    return value if value > 0 else 0.0


async def recover_stale_effects(
    db: AsyncSession, *, stale_seconds: int = 300, now: Optional[datetime] = None
) -> int:
    moment = now or _now()
    threshold = moment - timedelta(seconds=max(0, stale_seconds))
    rows = (
        await db.execute(select(PaEffect).where(PaEffect.status == "running"))
    ).scalars().all()
    recovered = 0
    for row in rows:
        updated = row.updated_at
        if updated is not None and updated.tzinfo is None:
            updated = updated.replace(tzinfo=timezone.utc)
        if stale_seconds > 0 and updated is not None and updated > threshold:
            continue
        if int(row.attempts or 0) >= int(row.max_attempts or 3):
            row.status = "dead"
            row.finished_at = moment
            row.last_error = row.last_error or "启动恢复：超过最大重试次数"
        else:
            row.status = "pending"
            row.available_at = moment
        row.updated_at = moment
        recovered += 1
    if recovered:
        await db.commit()
    return recovered


async def process_next_effect(
    db: AsyncSession,
    *,
    supervisor: Any = None,
    now: Optional[datetime] = None,
    user: Any = None,
) -> Optional[dict[str, Any]]:
    service = PaTaskService(db)
    claimed = await service.claim_effect(user, now=now)
    if claimed is None:
        return None
    if supervisor is None:
        from src.build.dsh import get_supervisor  # noqa: PLC0415

        supervisor = get_supervisor()
    try:
        result = await service.process_effect(claimed["id"], supervisor)
    except Exception as exc:  # noqa: BLE001 单条 effect 异常转失败重试，不拖垮循环
        config_logger.warning(
            "process effect failed id=%s: %s: %s", claimed.get("id"), type(exc).__name__, exc
        )
        try:
            out = await service.fail_effect(claimed["id"], exc)
            result = {"processed": False, "effect": out, "error": str(exc)}
        except Exception as inner:  # noqa: BLE001
            result = {"processed": False, "error": f"{type(inner).__name__}: {inner}"}
    return {"effect_id": claimed["id"], "kind": claimed.get("kind"), **result}


async def process_due_effects(
    db: AsyncSession,
    *,
    supervisor: Any = None,
    limit: int = 5,
    now: Optional[datetime] = None,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for _ in range(max(1, int(limit))):
        item = await process_next_effect(db, supervisor=supervisor, now=now)
        if item is None:
            break
        results.append(item)
    return results


async def effect_worker_loop() -> None:
    from src.client import async_session  # noqa: PLC0415
    from src.rls import rls_bypass  # noqa: PLC0415

    interval = effect_worker_interval()
    if interval <= 0:
        return
    first = True
    while True:
        await asyncio.sleep(interval)
        try:
            async with async_session() as db:
                with rls_bypass():
                    if first:
                        await recover_stale_effects(db, stale_seconds=300)
                        first = False
                    results = await process_due_effects(db, limit=5)
            for item in results:
                effect = item.get("effect") if isinstance(item.get("effect"), dict) else {}
                if effect.get("status") in ("dead", "failed"):
                    config_logger.warning("PA effect terminal failure: %s", item)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            config_logger.warning("PA effect worker error: %s: %s", type(exc).__name__, exc)
