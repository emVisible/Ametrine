"""Agent / PA 运行健康快照：聚合但脱敏（无路径、密钥、正文或他人内容）。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.jobs.queue import backlog_stats
from src.jobs.registry import get_worker_registry
from src.models import (
    BuildSession,
    KbIngestJob,
    PaAttention,
    PaEffect,
    PaProjectJob,
    User,
)

from .policy import runtime_readiness_info


async def agent_health_snapshot(
    db: AsyncSession, user: User, *, is_admin: bool
) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    runtime = runtime_readiness_info()
    dsh_version = ""
    try:
        from src.build import lock  # noqa: PLC0415

        dsh_version = str(lock.version())
    except Exception:  # noqa: BLE001
        dsh_version = ""
    active_runtimes = 0
    try:
        from src.build import dsh as dsh_module  # noqa: PLC0415

        supervisor = getattr(dsh_module, "_supervisor", None)
        if supervisor is not None:
            active_runtimes = len(getattr(supervisor, "_entries", {}) or {})
    except Exception:  # noqa: BLE001
        active_runtimes = 0

    session_conds = [BuildSession.meta["surface"].astext == "amy", BuildSession.archived.is_(False)]
    attention_conds = [PaAttention.status == "pending"]
    job_conds: list[Any] = []
    effect_conds: list[Any] = []
    kb_job_conds: list[Any] = []
    if not is_admin:
        session_conds.append(BuildSession.user_id == user.id)
        attention_conds.append(PaAttention.user_id == user.id)
        job_conds.append(PaProjectJob.user_id == user.id)
        effect_conds.append(PaEffect.user_id == user.id)
        kb_job_conds.append(KbIngestJob.user_id == user.id)

    hidden_sessions = int(
        (
            await db.execute(
                select(func.count()).select_from(BuildSession).where(*session_conds)
            )
        ).scalar_one()
        or 0
    )
    pending_attention = int(
        (
            await db.execute(
                select(func.count()).select_from(PaAttention).where(*attention_conds)
            )
        ).scalar_one()
        or 0
    )
    job_rows = (
        await db.execute(select(PaProjectJob).where(*job_conds))
    ).scalars().all()
    effect_rows = (
        await db.execute(select(PaEffect).where(*effect_conds))
    ).scalars().all()
    kb_job_rows = (
        await db.execute(select(KbIngestJob).where(*kb_job_conds))
    ).scalars().all()
    workers = get_worker_registry().snapshot() if is_admin else []
    rerank = {"bound": False, "degraded": None}
    try:
        from src.inference import bindings  # noqa: PLC0415

        spec = bindings.current_spec("rerank")
        rerank = {
            "bound": bool(spec is not None or bindings.current("rerank")),
            "degraded": bool(bindings.current_mode() == "remote" and spec is None),
        }
    except Exception:  # noqa: BLE001 健康快照不因绑定读取失败而 500
        rerank = {"bound": False, "degraded": False}
    return {
        "generated_at": now.isoformat(),
        "runtime": {
            "dsh_present": bool(runtime.get("runtime_present")),
            "dsh_version": dsh_version,
            "build_bound": bool(runtime.get("build_bound")),
            "build_degraded": bool(runtime.get("build_degraded")),
            "reason": str(runtime.get("reason") or ""),
            "active_runtimes": active_runtimes,
        },
        "sessions": {"active_hidden": hidden_sessions},
        "attention": {"pending": pending_attention},
        "jobs": backlog_stats(job_rows, now=now),
        "effects": backlog_stats(effect_rows, now=now),
        "kb_jobs": backlog_stats(kb_job_rows, now=now),
        "rerank": rerank,
        "workers_visible": bool(is_admin),
        "workers": workers,
    }
