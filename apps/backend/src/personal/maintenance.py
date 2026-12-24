"""Periodic memory maintenance (simplified Dreaming) and health snapshot."""

from __future__ import annotations

import hashlib
from datetime import datetime, time, timedelta, timezone
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import (
    PersonalLedger,
    PersonalMemoryItem,
    PersonalMemoryJob,
    User,
)

from src.user.preferences import user_memory_preferences

from .projection import MemoryProjection, item_to_dict
from .typed import (
    decay_factor,
    ensure_aware,
    normalize_space,
    normalize_type,
    now_utc,
    terms,
)

ARCHIVE_FACTOR = 0.12
MERGE_JACCARD = 0.82
MAX_MAINTENANCE_ITEMS = 500


def _jaccard(a: str, b: str) -> float:
    ta, tb = terms(a), terms(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / float(len(ta | tb))




def public_job_summary(summary: dict[str, Any] | None) -> dict[str, Any]:
    """Strip bulky rollback snapshots while telling callers if rollback is possible."""
    out = dict(summary or {})
    changes = out.pop("changes", None)
    if isinstance(changes, list):
        out["change_count"] = len(changes)
        out["rollback_available"] = bool(changes) and not out.get("rolled_back_at")
    return out


async def run_maintenance(
    db: AsyncSession,
    tenant_id: int,
    *,
    actor: str = "memory",
    now: datetime | None = None,
    user_id: int | None = None,
) -> dict[str, Any]:
    now = ensure_aware(now) or now_utc()
    projection = MemoryProjection(db)
    owner = await db.get(User, int(user_id)) if user_id is not None else None
    prefs = user_memory_preferences(owner) if user_id is not None else None
    allow_auto_accept = prefs is None or (
        prefs["auto_maintenance"] and int(prefs["auto_accept_hours"]) > 0
    )
    changes: list[dict[str, Any]] = []
    summary: dict[str, Any] = {
        "tenant_id": int(tenant_id),
        "auto_accepted": 0,
        "expired": 0,
        "archived": 0,
        "merged": 0,
        "conflicts": 0,
        "checked": 0,
        "changes": changes,
        "generated_at": now.isoformat(),
    }
    if allow_auto_accept:
        summary["auto_accepted"] = await projection.auto_accept_due_candidates(
            int(tenant_id), actor=actor, track=changes
        )
    rows = (
        await db.execute(
            select(PersonalMemoryItem)
            .where(PersonalMemoryItem.tenant_id == int(tenant_id))
            .order_by(PersonalMemoryItem.updated_at.desc())
            .limit(MAX_MAINTENANCE_ITEMS)
        )
    ).scalars().all()
    summary["checked"] = len(rows)

    # 1) Expire items past valid_until.
    for row in rows:
        if row.status not in ("active", "candidate", "contested", "withheld"):
            continue
        if row.certified or row.pinned:
            continue
        until = ensure_aware(row.valid_until)
        if until is not None and until <= now:
            before = item_to_dict(row)
            updated = await projection._state_change(
                tenant_id, row.id, actor=actor, op="expire",
                new_values={"status": "expired", "auto_accept_at": None},
            )
            changes.append({
                "op": "expire", "item_id": row.id, "before": before,
                "after_version": int(updated.version or 1),
            })
            summary["expired"] += 1

    # 2) Archive stale active items that have decayed below the floor.
    rows = (
        await db.execute(
            select(PersonalMemoryItem)
            .where(
                PersonalMemoryItem.tenant_id == int(tenant_id),
                PersonalMemoryItem.status == "active",
            )
            .order_by(PersonalMemoryItem.updated_at.desc())
            .limit(MAX_MAINTENANCE_ITEMS)
        )
    ).scalars().all()
    for row in rows:
        if row.certified or row.pinned or row.origin in ("user_stated", "user_confirmed", "corrected"):
            continue
        factor = decay_factor(
            row.decay_class or "fact", row.last_used_at, row.created_at, now
        )
        if factor < ARCHIVE_FACTOR:
            before = item_to_dict(row)
            updated = await projection.archive_item(
                tenant_id, row.id, actor=actor, note="长期未使用，自动归档（可恢复）"
            )
            changes.append({
                "op": "archive", "item_id": row.id, "before": before,
                "after_version": int(updated.version or 1),
            })
            summary["archived"] += 1

    # 3) Deduplicate near-identical unprotected items; keep evidence and history.
    rows = (
        await db.execute(
            select(PersonalMemoryItem)
            .where(
                PersonalMemoryItem.tenant_id == int(tenant_id),
                PersonalMemoryItem.status.in_(("active", "candidate")),
            )
            .order_by(PersonalMemoryItem.created_at.asc(), PersonalMemoryItem.id.asc())
            .limit(MAX_MAINTENANCE_ITEMS)
        )
    ).scalars().all()
    kept: list[PersonalMemoryItem] = []
    removed: set[str] = set()
    for row in rows:
        if row.id in removed:
            continue
        duplicate_of: PersonalMemoryItem | None = None
        for existing in kept:
            if existing.id == row.id:
                continue
            if existing.space != row.space or existing.memory_type != row.memory_type:
                continue
            if existing.status != row.status:
                continue
            if _jaccard(existing.text, row.text) >= MERGE_JACCARD:
                duplicate_of = existing
                break
        if duplicate_of is None:
            kept.append(row)
            continue
        # Preserve protected items: do not rewrite/supersede certified/pinned cards.
        if (
            row.certified or row.pinned or duplicate_of.certified or duplicate_of.pinned
            or row.origin in ("user_stated", "user_confirmed", "corrected")
            or duplicate_of.origin in ("user_stated", "user_confirmed", "corrected")
        ):
            kept.append(row)
            continue
        before_kept = item_to_dict(duplicate_of)
        before_dup = item_to_dict(row)
        merged = list(duplicate_of.evidence or [])
        known = {(e.get("source_id"), e.get("quote")) for e in merged if isinstance(e, dict)}
        for entry in row.evidence or []:
            if isinstance(entry, dict):
                key = (entry.get("source_id"), entry.get("quote"))
                if key not in known:
                    merged.append(entry)
                    known.add(key)
        duplicate_of.evidence = merged[:12]
        duplicate_of.version = int(duplicate_of.version or 1) + 1
        duplicate_of.updated_at = now
        await projection._append_trace(
            tenant_id, actor=actor, op="merge", item=duplicate_of,
            extra={"merged_from": row.id},
        )
        row.status = "superseded"
        row.superseded_by_id = duplicate_of.id
        row.valid_until = row.valid_until or now
        row.version = int(row.version or 1) + 1
        row.updated_at = now
        await projection._append_trace(
            tenant_id, actor=actor, op="merge_into", item=row,
            extra={"merged_into": duplicate_of.id},
        )
        changes.append({
            "op": "merge", "item_id": duplicate_of.id, "before": before_kept,
            "after_version": int(duplicate_of.version or 1),
        })
        changes.append({
            "op": "merge_into", "item_id": row.id, "before": before_dup,
            "after_version": int(row.version or 1),
        })
        removed.add(row.id)
        summary["merged"] += 1

    # 4) Same entity_key divergent active values -> freeze as conflict group.
    active = (
        await db.execute(
            select(PersonalMemoryItem).where(
                PersonalMemoryItem.tenant_id == int(tenant_id),
                PersonalMemoryItem.status == "active",
                PersonalMemoryItem.entity_key.is_not(None),
            )
        )
    ).scalars().all()
    groups: dict[tuple[str, str, str], list[PersonalMemoryItem]] = {}
    for row in active:
        groups.setdefault((row.space, row.memory_type, row.entity_key or ""), []).append(row)
    for group_rows in groups.values():
        distinct = {r.text.strip().lower() for r in group_rows}
        if len(group_rows) > 1 and len(distinct) > 1:
            group_id = group_rows[0].id
            for row in group_rows:
                if row.status == "active":
                    before = item_to_dict(row)
                    updated = await projection.mark_contested(
                        tenant_id, row.id, actor=actor, conflict_group=group_id,
                        note="同一实体出现多个不同值，等待裁决",
                    )
                    changes.append({
                        "op": "conflict", "item_id": row.id, "before": before,
                        "after_version": int(updated.version or 1),
                    })
            summary["conflicts"] += 1

    await db.commit()
    return summary


async def ensure_daily_jobs(
    db: AsyncSession,
    *,
    now: datetime | None = None,
    lookback_days: int = 7,
) -> dict[str, Any]:
    """Enqueue daily maintenance jobs for active personal users (local-day based)."""
    from .worker import enqueue_job  # noqa: PLC0415

    now = ensure_aware(now) or now_utc()
    users = (
        await db.execute(
            select(User).where(User.personal_tenant_id.is_not(None), User.is_active.is_(True))
        )
    ).scalars().all()
    created = 0
    skipped = 0
    for user in users:
        tenant_id = int(user.personal_tenant_id)
        mem_prefs = user_memory_preferences(user)
        if not mem_prefs["auto_maintenance"]:
            skipped += 1
            continue
        prefs = (user.preferences or {}).get("personal") or {}
        tz_name = str(prefs.get("timezone") or "Asia/Shanghai")
        try:
            tz = ZoneInfo(tz_name)
        except Exception:  # noqa: BLE001
            tz = ZoneInfo("Asia/Shanghai")
        local_now = now.astimezone(tz)
        # Daily maintenance only after 03:30 local; tests can pass a later time.
        if local_now.hour < 3:
            skipped += 1
            continue
        for offset in range(lookback_days):
            day = (local_now.date() - timedelta(days=offset))
            day_start = datetime.combine(day, time.min, tzinfo=tz).astimezone(timezone.utc)
            day_end = (datetime.combine(day, time.min, tzinfo=tz) + timedelta(days=1)).astimezone(timezone.utc)
            # Only create a job for days with ledger activity (no empty-user work).
            has_activity = await db.scalar(
                select(func.count())
                .select_from(PersonalLedger)
                .where(
                    PersonalLedger.tenant_id == tenant_id,
                    PersonalLedger.recorded_at >= day_start,
                    PersonalLedger.recorded_at < day_end,
                )
            )
            if not int(has_activity or 0):
                continue
            key = f"daily_maintain:{user.id}:{day.isoformat()}"
            existing = await db.scalar(
                select(PersonalMemoryJob.id).where(PersonalMemoryJob.dedupe_key == key)
            )
            if existing is not None:
                skipped += 1
                continue
            await enqueue_job(
                db,
                tenant_id=tenant_id,
                user_id=user.id,
                job_type="daily_maintain",
                source_kind="day",
                source_id=day.isoformat(),
                dedupe_key=key,
                payload={"date": day.isoformat()},
                run_after=now if offset == 0 else day_end,
                max_attempts=2,
            )
            created += 1
    await db.commit()
    return {"created": created, "skipped": skipped}


async def memory_health(
    db: AsyncSession, tenant_id: int, *, user: User | None = None
) -> dict[str, Any]:
    counts_rows = (
        await db.execute(
            select(PersonalMemoryItem.status, func.count())
            .where(PersonalMemoryItem.tenant_id == int(tenant_id))
            .group_by(PersonalMemoryItem.status)
        )
    ).all()
    counts = {str(status or "unknown"): int(count) for status, count in counts_rows}
    total = sum(counts.values())
    candidate_due = int(
        await db.scalar(
            select(func.count()).select_from(PersonalMemoryItem).where(
                PersonalMemoryItem.tenant_id == int(tenant_id),
                PersonalMemoryItem.status == "candidate",
                PersonalMemoryItem.review_status == "pending",
                PersonalMemoryItem.auto_accept_at.is_not(None),
                PersonalMemoryItem.auto_accept_at <= now_utc(),
            )
        )
        or 0
    )
    job_rows = (
        await db.execute(
            select(PersonalMemoryJob.status, func.count())
            .where(PersonalMemoryJob.tenant_id == int(tenant_id))
            .group_by(PersonalMemoryJob.status)
        )
    ).all()
    jobs = {str(status or "unknown"): int(count) for status, count in job_rows}
    last_job = (
        await db.execute(
            select(PersonalMemoryJob)
            .where(PersonalMemoryJob.tenant_id == int(tenant_id))
            .order_by(PersonalMemoryJob.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    failed = jobs.get("failed", 0)
    status = "empty" if total == 0 else "ok"
    if total and candidate_due:
        status = "attention"
    # A failed background job is surfaced even when the projection is still empty.
    if failed:
        status = "error"
    out: dict[str, Any] = {
        "status": status,
        "counts": counts,
        "total": total,
        "candidate_due": candidate_due,
        "jobs": jobs,
        "last_job": {
            "id": last_job.id,
            "job_type": last_job.job_type,
            "status": last_job.status,
            "summary": public_job_summary(last_job.result_summary),
            "finished_at": last_job.finished_at.isoformat() if last_job.finished_at else None,
            "last_error": last_job.last_error,
        }
        if last_job is not None else None,
    }
    if user is not None:
        from .usage import memory_llm_status  # noqa: PLC0415

        out["llm"] = await memory_llm_status(
            db, tenant_id=int(tenant_id), user=user
        )
    return out

async def rollback_maintenance(
    db: AsyncSession,
    tenant_id: int,
    job: PersonalMemoryJob,
    *,
    actor: str = "memory",
) -> dict[str, Any]:
    """Undo a completed maintenance job back to each item's pre-maintenance snapshot.

    Items changed by the user after the job, or certified/pinned items, are never
    overwritten. Rollback itself is appended as memory ledger traces so it stays auditable.
    """
    from fastapi import HTTPException  # noqa: PLC0415

    if job is None or int(job.tenant_id) != int(tenant_id):
        raise HTTPException(status_code=404, detail="整理任务不存在")
    if job.job_type not in ("daily_maintain", "manual_maintain"):
        raise HTTPException(status_code=422, detail="该任务不是记忆整理任务")
    if job.status != "done":
        raise HTTPException(status_code=409, detail="只能回滚已完成的整理任务")
    summary = dict(job.result_summary or {})
    if summary.get("rolled_back_at"):
        raise HTTPException(status_code=409, detail="该整理任务已经回滚过")
    changes = summary.get("changes")
    if not isinstance(changes, list) or not changes:
        raise HTTPException(status_code=409, detail="该整理任务没有可回滚的变更")

    # Collapse multiple mutations of the same item into its earliest pre-job state.
    initial: dict[str, dict[str, Any]] = {}
    final_version: dict[str, int | None] = {}
    for change in changes:
        if not isinstance(change, dict):
            continue
        item_id = str(change.get("item_id") or "")
        before = change.get("before")
        if not item_id or not isinstance(before, dict):
            continue
        if item_id not in initial:
            initial[item_id] = before
        final_version[item_id] = change.get("after_version")

    projection = MemoryProjection(db)
    now = now_utc()
    rolled = 0
    skipped: list[str] = []
    for item_id, before in initial.items():
        row = await db.get(PersonalMemoryItem, item_id)
        if row is None or int(row.tenant_id) != int(tenant_id):
            skipped.append(item_id)
            continue
        # Never overwrite protected cards or edits made after maintenance.
        if row.certified or row.pinned:
            skipped.append(item_id)
            continue
        expected = final_version.get(item_id)
        if expected is not None and int(row.version or 1) != int(expected):
            skipped.append(item_id)
            continue
        projection._apply_snapshot(row, before)
        row.tenant_id = int(tenant_id)
        row.version = max(
            int(before.get("version") or 1), int(expected or 0)
        ) + 1
        row.updated_at = now
        await projection._append_trace(
            tenant_id,
            actor=actor,
            op="rollback_maintenance",
            item=row,
            extra={"job_id": job.id},
        )
        rolled += 1
    summary["rolled_back_at"] = now.isoformat()
    summary["rolled_back"] = rolled
    summary["rollback_skipped"] = skipped
    job.result_summary = summary
    await db.commit()
    return {
        "ok": True,
        "job_id": job.id,
        "rolled_back": rolled,
        "skipped": skipped,
        "rolled_back_at": summary["rolled_back_at"],
        "changes": changes,
    }
