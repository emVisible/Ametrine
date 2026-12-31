"""Persistent memory job queue + background worker loop."""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.client import async_session
from src.context_taint import message_meta_taint, refs_taint
from src.middleware.logger import config_logger
from src.models import (
    Conversation,
    Message,
    PaAttention,
    PaTask,
    PaTaskReport,
    PersonalMemoryItem,
    PersonalMemoryJob,
    User,
)

from .maintenance import ensure_daily_jobs, run_maintenance
from .pipeline import (
    IDLE_SECONDS_DEFAULT,
    _active_existing,
    extract_candidates,
    ingest_candidates,
    prefilter,
)
from src.user.preferences import user_memory_preferences

from .projection import MemoryProjection
from .typed import ensure_aware, now_utc
from .usage import try_consume_memory_llm_call


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return ensure_aware(value).isoformat()


def _parse_uuid(value: Any) -> UUID | None:
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


async def _extract_with_budget(
    db: AsyncSession,
    *,
    tenant_id: int,
    owner: User | None,
    sources: list[dict[str, Any]],
    existing: list[dict[str, Any]],
    llm_call: Callable[[str], str] | None,
    use_llm: bool,
    companion_id: str | None = "amy",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    ok, _reasons = prefilter(sources)
    allowed = False
    skip_reason = "use_llm_false"
    if use_llm and ok:
        allowed, skip_reason = await try_consume_memory_llm_call(
            db, tenant_id=int(tenant_id), user=owner
        )
    elif use_llm and not ok:
        skip_reason = "prefiltered"
    candidates, meta = await extract_candidates(
        sources, existing, llm_call=llm_call, use_llm=allowed, companion_id=companion_id
    )
    meta["llm_allowed"] = allowed
    if not allowed:
        meta["llm_skipped"] = skip_reason
    return candidates, meta


def memory_idle_seconds() -> int:
    raw = os.environ.get("AMETRINE_MEMORY_IDLE_SECONDS")
    if raw is None:
        return IDLE_SECONDS_DEFAULT
    try:
        return max(1, int(raw))
    except ValueError:
        return IDLE_SECONDS_DEFAULT


def memory_worker_interval() -> float:
    raw = os.environ.get("AMETRINE_MEMORY_WORKER_SECONDS")
    if raw is None:
        return 30.0
    try:
        value = float(raw)
    except ValueError:
        return 30.0
    return max(1.0, value) if value > 0 else 0.0


async def enqueue_job(
    db: AsyncSession,
    *,
    tenant_id: int,
    user_id: int,
    job_type: str,
    source_kind: str = "",
    source_id: str = "",
    dedupe_key: str,
    payload: dict[str, Any] | None = None,
    run_after: datetime | None = None,
    max_attempts: int = 3,
) -> PersonalMemoryJob:
    existing = await db.scalar(
        select(PersonalMemoryJob).where(PersonalMemoryJob.dedupe_key == dedupe_key)
    )
    if existing is not None:
        return existing
    row = PersonalMemoryJob(
        id=f"job-{uuid4().hex[:20]}",
        tenant_id=int(tenant_id),
        user_id=int(user_id),
        job_type=job_type,
        source_kind=source_kind,
        source_id=source_id,
        dedupe_key=dedupe_key,
        payload=payload or {},
        status="pending",
        run_after=ensure_aware(run_after) or now_utc(),
        max_attempts=max_attempts,
    )
    db.add(row)
    try:
        await db.flush()
    except Exception:
        await db.rollback()
        existing = await db.scalar(
            select(PersonalMemoryJob).where(PersonalMemoryJob.dedupe_key == dedupe_key)
        )
        if existing is not None:
            return existing
        raise
    return row


async def schedule_turn_extract(
    db: AsyncSession,
    *,
    user: User,
    conversation_id: str,
    message_id: str | None = None,
    last_message_at: datetime | None = None,
    idle_seconds: int | None = None,
    commit: bool = True,
) -> PersonalMemoryJob | None:
    """Debounced per-conversation idle job: reschedules existing pending job."""
    if not user_memory_preferences(user)["auto_maintenance"]:
        return None
    projection = MemoryProjection(db)
    try:
        tenant_id = await projection.tenant_for_user(user)
    except HTTPException:
        return None
    idle = int(idle_seconds if idle_seconds is not None else memory_idle_seconds())
    anchor = ensure_aware(last_message_at) or now_utc()
    run_after = anchor + timedelta(seconds=idle)
    pending = (
        await db.execute(
            select(PersonalMemoryJob).where(
                PersonalMemoryJob.job_type == "turn_extract",
                PersonalMemoryJob.source_kind == "conversation",
                PersonalMemoryJob.source_id == str(conversation_id),
                PersonalMemoryJob.status.in_(("pending", "paused")),
            )
        )
    ).scalars().first()
    if pending is not None:
        pending.run_after = run_after
        pending.payload = {
            **dict(pending.payload or {}),
            "conversation_id": str(conversation_id),
            "last_message_id": str(message_id or ""),
        }
        pending.status = "pending"
        if commit:
            await db.commit()
        return pending
    job = await enqueue_job(
        db,
        tenant_id=tenant_id,
        user_id=user.id,
        job_type="turn_extract",
        source_kind="conversation",
        source_id=str(conversation_id),
        dedupe_key=f"turn_extract:{conversation_id}:{message_id or uuid4().hex}",
        payload={
            "conversation_id": str(conversation_id),
            "last_message_id": str(message_id or ""),
        },
        run_after=run_after,
    )
    if commit:
        await db.commit()
    return job


async def enqueue_task_reflect(
    db: AsyncSession,
    *,
    user: User,
    task_id: str,
    report_id: str | None = None,
    attention_id: str | None = None,
    source_kind: str = "task_report",
    source_id: str | None = None,
    commit: bool = True,
) -> PersonalMemoryJob | None:
    if not user_memory_preferences(user)["auto_maintenance"]:
        return None
    projection = MemoryProjection(db)
    try:
        tenant_id = await projection.tenant_for_user(user)
    except HTTPException:
        return None
    ref = source_id or report_id or attention_id or task_id
    dedupe_key = f"task_reflect:{task_id}:{report_id or attention_id or 'done'}:{source_kind}"
    job = await enqueue_job(
        db,
        tenant_id=tenant_id,
        user_id=user.id,
        job_type="task_reflect",
        source_kind=source_kind,
        source_id=str(ref),
        dedupe_key=dedupe_key,
        payload={
            "task_id": str(task_id),
            "report_id": str(report_id) if report_id else None,
            "attention_id": str(attention_id) if attention_id else None,
            "source_kind": source_kind,
        },
        max_attempts=2,
    )
    if commit:
        await db.commit()
    return job


async def enqueue_manual_maintain(
    db: AsyncSession, *, user: User, commit: bool = True
) -> PersonalMemoryJob | None:
    projection = MemoryProjection(db)
    try:
        tenant_id = await projection.tenant_for_user(user)
    except HTTPException:
        return None
    job = await enqueue_job(
        db,
        tenant_id=tenant_id,
        user_id=user.id,
        job_type="manual_maintain",
        source_kind="manual",
        source_id=str(user.id),
        dedupe_key=f"manual_maintain:{user.id}:{uuid4().hex}",
        payload={},
        max_attempts=1,
    )
    if commit:
        await db.commit()
    return job


async def _sources_from_conversation(
    db: AsyncSession, job: PersonalMemoryJob
) -> tuple[list[dict[str, Any]], Conversation | None, Message | None, bool]:
    """Returns (pending_sources, conversation, latest_message, needs_reschedule)."""
    conv_id = _parse_uuid((job.payload or {}).get("conversation_id") or job.source_id)
    if conv_id is None:
        return [], None, None, False
    conversation = await db.get(Conversation, conv_id)
    if conversation is None or int(conversation.user_id or 0) != int(job.user_id):
        return [], None, None, False
    if conversation.mode not in ("amy", None):
        # Only companion/PA threads feed memory; unrelated chat modes are skipped.
        return [], conversation, None, False
    if str((conversation.meta or {}).get("memory_mode") or "auto") in ("off", "inject_only"):
        # Thread-level memory mode can change between scheduling and processing;
        # inject_only/off never write new memories.
        return [], conversation, None, False
    all_messages = (
        await db.execute(
            select(Message)
            .where(Message.conversation_id == conv_id)
            .order_by(Message.created_at.asc(), Message.id.asc())
        )
    ).scalars().all()
    if not all_messages:
        return [], conversation, None, False
    latest = all_messages[-1]
    latest_at = ensure_aware(latest.created_at) or now_utc()
    if latest_at > now_utc() - timedelta(seconds=memory_idle_seconds()):
        return [], conversation, latest, True
    meta = dict(conversation.meta or {})
    processed_at_raw = meta.get("memory_processed_at")
    processed_id = str(meta.get("memory_processed_message_id") or "")
    processed_at = None
    if processed_at_raw:
        try:
            processed_at = datetime.fromisoformat(str(processed_at_raw))
        except ValueError:
            processed_at = None
    pending = []
    seen_marker = not processed_at and not processed_id
    for message in all_messages:
        mid = str(message.id)
        if not seen_marker:
            if mid == processed_id:
                seen_marker = True
                continue
            if processed_at is not None and (ensure_aware(message.created_at) or processed_at) <= ensure_aware(processed_at):
                continue
            seen_marker = True
        if message.content:
            pending.append(message)
    # Cap per-job window; older messages are skipped with audit count in job summary.
    pending = pending[-30:]
    sources = []
    for m in pending:
        taint = message_meta_taint(m.meta or {})
        sources.append(
            {
                "source_kind": "message",
                "source_id": str(m.id),
                "message_id": str(m.id),
                "conversation_id": str(conv_id),
                "role": m.role,
                "text": m.content,
                "trust_level": taint["trust_level"],
                "tainted": bool(taint["tainted"]),
            }
        )
    return sources, conversation, latest, False


async def _process_turn_extract(
    db: AsyncSession, job: PersonalMemoryJob, *, llm_call: Callable[[str], str] | None, use_llm: bool
) -> dict[str, Any]:
    sources, conversation, latest, needs_reschedule = await _sources_from_conversation(db, job)
    if needs_reschedule and latest is not None:
        latest_at = ensure_aware(latest.created_at) or now_utc()
        job.status = "pending"
        job.locked_at = None
        job.attempts = max(0, int(job.attempts or 1) - 1)
        job.run_after = latest_at + timedelta(seconds=memory_idle_seconds())
        await db.commit()
        return {"skipped": "not_idle", "rescheduled": _iso(job.run_after)}
    if not sources or conversation is None or latest is None:
        return {"skipped": "no_messages"}
    owner = await db.get(User, job.user_id)
    prefs = user_memory_preferences(owner)
    if not prefs["auto_maintenance"]:
        return {"skipped": "auto_maintenance_off"}
    companion_id = str((conversation.meta or {}).get("companion_id") or "amy")
    projection = MemoryProjection(db)
    existing = await _active_existing(projection, job.tenant_id)
    candidates, meta = await _extract_with_budget(
        db,
        tenant_id=job.tenant_id,
        owner=owner,
        sources=sources,
        existing=existing,
        llm_call=llm_call,
        use_llm=use_llm,
        companion_id=companion_id,
    )
    summary = await ingest_candidates(
        db,
        job.tenant_id,
        actor=f"user:{job.user_id}",
        sources=sources,
        candidates=candidates,
        auto_accept_ttl=int(prefs["auto_accept_hours"]),
        companion_id=companion_id,
    )
    conversation.meta = {
        **dict(conversation.meta or {}),
        "memory_processed_at": _iso(latest.created_at) or now_utc().isoformat(),
        "memory_processed_message_id": str(latest.id),
    }
    await db.commit()
    return {
        "messages": len(sources),
        "candidates": len(candidates),
        "prefilter": meta,
        "ingest": summary,
    }


async def _process_task_reflect(
    db: AsyncSession, job: PersonalMemoryJob, *, llm_call: Callable[[str], str] | None, use_llm: bool
) -> dict[str, Any]:
    payload = dict(job.payload or {})
    task_uuid = _parse_uuid(payload.get("task_id"))
    if task_uuid is None:
        return {"skipped": "bad_task_id"}
    task = await db.get(PaTask, task_uuid)
    if task is None or int(task.user_id) != int(job.user_id):
        return {"skipped": "task_not_found"}
    task_taint = refs_taint(task.context_refs or [])
    source_trust = {
        "trust_level": task_taint["trust_level"],
        "tainted": bool(task_taint["tainted"]),
    }
    sources: list[dict[str, Any]] = []
    if task.title or task.goal:
        sources.append(
            {
                "source_kind": "task",
                "source_id": str(task.id),
                "task_id": str(task.id),
                "title": task.title,
                "goal": task.goal,
                "text": f"{task.title}\n{task.goal}".strip(),
                **source_trust,
            }
        )
    report_id = _parse_uuid(payload.get("report_id"))
    if report_id is not None:
        report = await db.get(PaTaskReport, report_id)
        if report is not None and report.task_id == task.id:
            text = "\n".join(
                p for p in (
                    report.summary,
                    report.next_action or "",
                    str((report.evidence or {}).get("summary") or ""),
                ) if p
            )
            if text.strip():
                sources.append(
                    {
                        "source_kind": "task_report",
                        "source_id": str(report.id),
                        "report_id": str(report.id),
                        "task_id": str(task.id),
                        "text": text[:6000],
                        **source_trust,
                    }
                )
    attention_id = _parse_uuid(payload.get("attention_id"))
    if attention_id is not None:
        att = await db.get(PaAttention, attention_id)
        if att is not None and att.task_id == task.id:
            response_text = ""
            if isinstance(att.response, dict):
                response_text = " ".join(
                    str(v) for k, v in att.response.items()
                    if k in ("answer", "choice", "text", "note", "value") and v is not None
                )
            elif att.response is not None:
                response_text = str(att.response)
            text = "\n".join(x for x in (att.human_action, response_text) if x)
            if text.strip():
                sources.append(
                    {
                        "source_kind": "attention",
                        "source_id": str(att.id),
                        "attention_id": str(att.id),
                        "task_id": str(task.id),
                        "text": text[:4000],
                        **source_trust,
                    }
                )
    if not sources:
        return {"skipped": "no_task_content"}
    owner = await db.get(User, job.user_id)
    prefs = user_memory_preferences(owner)
    if not prefs["auto_maintenance"]:
        return {"skipped": "auto_maintenance_off"}
    projection = MemoryProjection(db)
    existing = await _active_existing(projection, job.tenant_id)
    candidates, meta = await _extract_with_budget(
        db,
        tenant_id=job.tenant_id,
        owner=owner,
        sources=sources,
        existing=existing,
        llm_call=llm_call,
        use_llm=use_llm,
        companion_id=None,
    )
    # Task outcomes never preserve task state/PR numbers as memory; only reusable notes.
    summary = await ingest_candidates(
        db,
        job.tenant_id,
        actor=f"user:{job.user_id}",
        sources=sources,
        candidates=candidates,
        auto_accept_ttl=int(prefs["auto_accept_hours"]),
        companion_id=None,
    )
    return {
        "sources": len(sources),
        "candidates": len(candidates),
        "prefilter": meta,
        "ingest": summary,
    }


async def process_job(
    db: AsyncSession,
    job: PersonalMemoryJob,
    *,
    llm_call: Callable[[str], str] | None = None,
    use_llm: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = ensure_aware(now) or now_utc()
    if job.status not in ("pending", "paused"):
        return {"skipped": f"status:{job.status}"}
    job.status = "running"
    job.locked_at = now
    job.started_at = job.started_at or now
    job.attempts = int(job.attempts or 0) + 1
    job.last_error = None
    await db.commit()
    try:
        if job.job_type == "turn_extract":
            result = await _process_turn_extract(db, job, llm_call=llm_call, use_llm=use_llm)
        elif job.job_type == "task_reflect":
            result = await _process_task_reflect(db, job, llm_call=llm_call, use_llm=use_llm)
        elif job.job_type in ("daily_maintain", "manual_maintain"):
            owner = await db.get(User, job.user_id)
            if job.job_type == "daily_maintain" and not user_memory_preferences(owner)["auto_maintenance"]:
                result = {"skipped": "auto_maintenance_off"}
            else:
                result = await run_maintenance(
                    db, job.tenant_id, actor=f"user:{job.user_id}", user_id=job.user_id, now=now
                )
            result["job_type"] = job.job_type
        else:
            result = {"skipped": f"unknown_job:{job.job_type}"}
        if job.status == "running":
            job.status = "done"
            job.finished_at = now_utc()
            job.locked_at = None
            job.result_summary = result
            await db.commit()
        return result
    except HTTPException as exc:
        await db.rollback()
        await db.refresh(job)
        await _mark_failed(db, job, str(exc.detail)[:500])
        return {"error": str(exc.detail)[:500]}
    except Exception as exc:  # noqa: BLE001 job failure must not crash loop
        await db.rollback()
        await db.refresh(job)
        await _mark_failed(db, job, f"{type(exc).__name__}: {exc}"[:500])
        config_logger.warning("memory job %s failed: %s", job.id, type(exc).__name__)
        return {"error": f"{type(exc).__name__}: {exc}"[:500]}


async def _mark_failed(db: AsyncSession, job: PersonalMemoryJob, error: str) -> None:
    job.last_error = error
    job.locked_at = None
    if int(job.attempts or 0) < int(job.max_attempts or 3):
        job.status = "pending"
        job.run_after = now_utc() + timedelta(seconds=60 * max(1, int(job.attempts or 1)))
    else:
        job.status = "failed"
        job.finished_at = now_utc()
    await db.commit()


async def _select_due_jobs(
    db: AsyncSession, *, now: datetime, limit: int = 10
) -> list[PersonalMemoryJob]:
    running_users = set(
        (
            await db.execute(
                select(PersonalMemoryJob.user_id).where(PersonalMemoryJob.status == "running")
            )
        ).scalars().all()
    )
    rows = (
        await db.execute(
            select(PersonalMemoryJob)
            .where(
                PersonalMemoryJob.status == "pending",
                PersonalMemoryJob.run_after <= now,
            )
            .order_by(PersonalMemoryJob.run_after.asc(), PersonalMemoryJob.created_at.asc())
            .limit(max(1, min(int(limit) * 3, 100)))
        )
    ).scalars().all()
    out: list[PersonalMemoryJob] = []
    seen_users: set[int] = set()
    for row in rows:
        if row.user_id in running_users or row.user_id in seen_users:
            continue
        out.append(row)
        seen_users.add(row.user_id)
        if len(out) >= limit:
            break
    return out


async def run_due_jobs(
    db: AsyncSession,
    *,
    now: datetime | None = None,
    limit: int = 10,
    llm_call: Callable[[str], str] | None = None,
    use_llm: bool = True,
) -> dict[str, Any]:
    now = ensure_aware(now) or now_utc()
    jobs = await _select_due_jobs(db, now=now, limit=limit)
    processed = 0
    results: list[dict[str, Any]] = []
    for job in jobs:
        result = await process_job(db, job, llm_call=llm_call, use_llm=use_llm, now=now)
        processed += 1
        results.append({"id": job.id, "type": job.job_type, "result": result})
    return {"processed": processed, "jobs": results}


async def recover_stale_jobs(
    db: AsyncSession, *, now: datetime | None = None, stale_seconds: int = 300
) -> int:
    now = ensure_aware(now) or now_utc()
    threshold = now - timedelta(seconds=max(0, stale_seconds))
    rows = (
        await db.execute(
            select(PersonalMemoryJob).where(PersonalMemoryJob.status == "running")
        )
    ).scalars().all()
    recovered = 0
    for row in rows:
        locked = ensure_aware(row.locked_at)
        if stale_seconds > 0 and locked is not None and locked > threshold:
            continue
        if int(row.attempts or 0) >= int(row.max_attempts or 3):
            row.status = "failed"
            row.finished_at = now
            row.last_error = row.last_error or "启动恢复：超过最大重试次数"
        else:
            row.status = "pending"
            row.run_after = now
            row.locked_at = None
        recovered += 1
    if recovered:
        await db.commit()
    return recovered


async def memory_worker_startup() -> dict[str, Any]:
    from src.rls import rls_bypass  # noqa: PLC0415

    async with async_session() as db:
        with rls_bypass():
            recovered = await recover_stale_jobs(db, stale_seconds=0)
            daily = await ensure_daily_jobs(db)
    return {"recovered": recovered, "daily": daily}


async def memory_worker_loop() -> None:
    from src.rls import rls_bypass, rls_scope  # noqa: PLC0415

    first = True
    while True:
        interval = memory_worker_interval()
        if interval <= 0:
            return
        if first:
            try:
                await memory_worker_startup()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 startup recovery must not kill app
                config_logger.warning("memory worker startup error: %s", type(exc).__name__)
            first = False
        await asyncio.sleep(interval)
        try:
            async with async_session() as db:
                with rls_bypass():
                    await recover_stale_jobs(db, stale_seconds=600)
                    await ensure_daily_jobs(db)
                    due_ids = [
                        (row.id, row.tenant_id)
                        for row in await _select_due_jobs(db, now=now_utc(), limit=10)
                    ]
            for job_id, tenant_id in due_ids:
                async with async_session() as db:
                    async with rls_scope(db, tenant_id):
                        job = await db.get(PersonalMemoryJob, job_id)
                        if job is not None and job.status == "pending":
                            await process_job(db, job, llm_call=None, use_llm=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 loop keeps running
            config_logger.warning("memory worker loop error: %s", type(exc).__name__)
