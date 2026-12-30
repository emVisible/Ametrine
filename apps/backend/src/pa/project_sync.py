"""PA 项目同步 worker：把 Build 会话事件确定性地转成项目 checkpoint/log。

不调用 LLM；只做幂等队列、可恢复重试、确定性摘要与来源记录。
"""

from __future__ import annotations

import asyncio
import os
import re
from datetime import datetime, timezone
from typing import Any, Optional
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.middleware.logger import config_logger
from src.models import (
    Artifact,
    BuildEvent,
    BuildInteraction,
    BuildRun,
    BuildSession,
    PaProjectJob,
    PaProjectLog,
    PaTask,
)

from src.build.session_scope import is_hidden_session, session_surface

from . import project_state
from .export import redact

MAX_EVENTS_PER_CHECKPOINT = 500
MAX_ARTIFACTS = 50
MAX_TEXT = 4000
_TEST_COMMAND_RE = re.compile(
    r"(?:pytest|py\.test|pnpm\s+(?:test|check|build)|npm\s+(?:test|run\s+\S+)|"
    r"vitest|jest|cargo\s+test|go\s+test|mvn\s+test|gradle\s+test|bun\s+test)",
    re.IGNORECASE,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _operator_interval() -> float:
    raw = os.environ.get("AMETRINE_PA_SYNC_INTERVAL_SECONDS")
    if raw is None:
        return 2.0
    try:
        value = float(raw)
    except ValueError:
        return 2.0
    return value if value > 0 else 0.0


def _backoff_seconds(attempts: int) -> int:
    return min(300, 5 * (2 ** max(0, attempts - 1)))


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _event_data(event: BuildEvent) -> dict[str, Any]:
    payload = _as_dict(event.payload)
    data = payload.get("data")
    return data if isinstance(data, dict) else payload


def _one_line(text: Any, limit: int = 500) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


async def enqueue_project_job(
    db: AsyncSession,
    *,
    workspace_id: UUID,
    user_id: Optional[int],
    kind: str,
    dedupe_key: str,
    payload: Optional[dict[str, Any]] = None,
    session_id: Optional[UUID] = None,
    available_at: Optional[datetime] = None,
    max_attempts: int = 3,
) -> PaProjectJob:
    existing = (
        await db.execute(
            select(PaProjectJob).where(
                PaProjectJob.workspace_id == workspace_id,
                PaProjectJob.dedupe_key == dedupe_key,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    row = PaProjectJob(
        workspace_id=workspace_id,
        session_id=session_id,
        user_id=user_id,
        kind=kind[:32],
        dedupe_key=dedupe_key[:255],
        payload=dict(payload or {}),
        status="pending",
        attempts=0,
        max_attempts=max(1, int(max_attempts)),
        available_at=available_at or _now(),
    )
    db.add(row)
    try:
        await db.commit()
        await db.refresh(row)
    except IntegrityError:
        await db.rollback()
        existing = (
            await db.execute(
                select(PaProjectJob).where(
                    PaProjectJob.workspace_id == workspace_id,
                    PaProjectJob.dedupe_key == dedupe_key,
                )
            )
        ).scalar_one()
        return existing
    return row


_MUTATING_TOOL_HINTS = (
    "write",
    "edit",
    "patch",
    "apply",
    "bash",
    "shell",
    "exec",
)


async def _hidden_session_has_work_signals(
    db: AsyncSession, session: BuildSession, to_seq: int
) -> bool:
    """隐藏 Amy 会话只有产生真实工作信号时才写项目 checkpoint（纯问答不污染）。"""
    if getattr(session, "task_id", None):
        return True
    linked_task = (
        await db.execute(
            select(PaTask.id)
            .where(
                (PaTask.session_id == session.id)
                | (PaTask.build_session_id == session.id)
            )
            .limit(1)
        )
    ).first()
    if linked_task is not None:
        return True
    artifact = (
        await db.execute(
            select(Artifact.id)
            .where(Artifact.session_id == session.id, Artifact.deleted_at.is_(None))
            .limit(1)
        )
    ).first()
    if artifact is not None:
        return True
    last_log = (
        await db.execute(
            select(PaProjectLog)
            .where(
                PaProjectLog.workspace_id == session.workspace_id,
                PaProjectLog.session_id == session.id,
                PaProjectLog.kind == "checkpoint",
            )
            .order_by(PaProjectLog.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    prev_seq = int(((last_log.source or {}) if last_log is not None else {}).get("to_seq") or 0)
    events = (
        await db.execute(
            select(BuildEvent)
            .where(
                BuildEvent.session_id == session.id,
                BuildEvent.seq > prev_seq,
                BuildEvent.seq <= int(to_seq),
            )
            .order_by(BuildEvent.seq.asc())
            .limit(MAX_EVENTS_PER_CHECKPOINT)
        )
    ).scalars().all()
    for event in events:
        if event.type in ("job/registered", "job/settled"):
            return True
        if event.type != "tool/call":
            continue
        data = _as_dict(event.payload.get("data")) if isinstance(event.payload, dict) else {}
        name = str(data.get("name") or data.get("toolName") or "").lower()
        if any(hint in name for hint in _MUTATING_TOOL_HINTS):
            return True
    return False


async def enqueue_checkpoint_for_session(
    db: AsyncSession,
    session: BuildSession,
    *,
    reason: str,
    run_id: UUID | str | None = None,
) -> Optional[PaProjectJob]:
    to_seq = int(
        (
            await db.execute(
                select(func.coalesce(func.max(BuildEvent.seq), 0)).where(
                    BuildEvent.session_id == session.id
                )
            )
        ).scalar_one()
        or 0
    )
    if to_seq <= 0:
        return None
    if is_hidden_session(session) and session_surface(session) == "amy":
        if not await _hidden_session_has_work_signals(db, session, to_seq):
            return None
    run_uuid: Optional[UUID] = None
    if run_id:
        try:
            run_uuid = run_id if isinstance(run_id, UUID) else UUID(str(run_id))
        except ValueError:
            run_uuid = None
    dedupe_key = f"checkpoint:{session.id}:{to_seq}"
    existing_log = (
        await db.execute(
            select(PaProjectLog.id).where(
                PaProjectLog.workspace_id == session.workspace_id,
                PaProjectLog.dedupe_key == dedupe_key,
            )
        )
    ).scalar_one_or_none()
    if existing_log is not None:
        return None
    return await enqueue_project_job(
        db,
        workspace_id=session.workspace_id,
        session_id=session.id,
        user_id=session.user_id,
        kind="checkpoint",
        dedupe_key=dedupe_key,
        payload={
            "session_id": str(session.id),
            "to_seq": to_seq,
            "reason": reason,
            "run_id": str(run_uuid) if run_uuid else None,
        },
    )


async def recover_stale_jobs(
    db: AsyncSession, *, stale_seconds: int = 300, now: Optional[datetime] = None
) -> int:
    from src.jobs.queue import recover_stale  # noqa: PLC0415

    return await recover_stale(
        db,
        PaProjectJob,
        stale_seconds=stale_seconds,
        now=now,
        stale_error="启动恢复：超过最大重试次数",
    )


async def claim_next_job(
    db: AsyncSession, *, now: Optional[datetime] = None
) -> Optional[PaProjectJob]:
    from src.jobs.queue import claim_one  # noqa: PLC0415

    return await claim_one(
        db,
        PaProjectJob,
        now=now,
        order_fields=(
            PaProjectJob.created_at.asc(),
            PaProjectJob.id.asc(),
        ),
    )


async def _previous_checkpoint_to_seq(
    db: AsyncSession, workspace_id: UUID, session_id: UUID
) -> int:
    rows = (
        await db.execute(
            select(PaProjectLog)
            .where(
                PaProjectLog.workspace_id == workspace_id,
                PaProjectLog.session_id == session_id,
                PaProjectLog.kind == "checkpoint",
            )
            .order_by(PaProjectLog.id.desc())
            .limit(5)
        )
    ).scalars().all()
    for row in rows:
        source = _as_dict(row.source)
        try:
            return int(source.get("to_seq") or 0)
        except (TypeError, ValueError):
            continue
    return 0


def _extract_events(events: list[BuildEvent]) -> dict[str, Any]:
    prompts: list[str] = []
    assistants: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    tests: list[dict[str, Any]] = []
    event_types: dict[str, int] = {}
    errors: list[str] = []
    for event in events:
        etype = event.type or ""
        event_types[etype] = event_types.get(etype, 0) + 1
        data = _event_data(event)
        if etype in ("ametrine/prompt", "user/message"):
            text = _one_line(data.get("text") or data.get("content") or "", 500)
            if text and text not in prompts:
                prompts.append(text)
        elif etype == "assistant/message":
            text = str(data.get("text") or data.get("content") or "").strip()
            if text:
                assistants.append(text)
        elif etype == "tool/call":
            name = str(data.get("name") or data.get("toolName") or data.get("tool") or "tool")
            args = data.get("arguments") if isinstance(data.get("arguments"), dict) else data
            # 参数可能是 JSON 字符串
            raw_args = data.get("arguments")
            if isinstance(raw_args, str):
                try:
                    import json

                    parsed = json.loads(raw_args)
                    if isinstance(parsed, dict):
                        args = parsed
                except Exception:  # noqa: BLE001
                    args = {"raw": raw_args}
            command = ""
            if isinstance(args, dict):
                command = str(
                    args.get("command") or args.get("cmd") or args.get("script") or ""
                ).strip()
            if len(tool_calls) < 20:
                tool_calls.append(
                    {
                        "name": name[:64],
                        "command": _one_line(command, 200),
                        "seq": event.seq,
                    }
                )
            if command and _TEST_COMMAND_RE.search(command):
                tests.append(
                    {
                        "command": _one_line(command, 240),
                        "status": "unknown",
                        "seq": event.seq,
                    }
                )
                if len(tests) > 10:
                    tests = tests[-10:]
        elif etype in ("ametrine/error", "turn/error"):
            msg = str(data.get("message") or data.get("error") or "").strip()
            if msg:
                errors.append(_one_line(msg, 300))
    return {
        "prompts": prompts[:20],
        "assistants": assistants,
        "tool_calls": tool_calls,
        "tests": tests,
        "event_types": event_types,
        "errors": errors[:10],
    }


async def extract_checkpoint(
    db: AsyncSession,
    session: BuildSession,
    *,
    from_seq: int,
    to_seq: int,
    reason: str = "",
    run_id: Optional[UUID] = None,
) -> tuple[str, dict[str, Any]]:
    events = (
        await db.execute(
            select(BuildEvent)
            .where(
                BuildEvent.session_id == session.id,
                BuildEvent.seq > int(from_seq),
                BuildEvent.seq <= int(to_seq),
            )
            .order_by(BuildEvent.seq.asc())
            .limit(MAX_EVENTS_PER_CHECKPOINT)
        )
    ).scalars().all()
    extracted = _extract_events(list(events))
    last_assistant = extracted["assistants"][-1] if extracted["assistants"] else ""
    if not last_assistant:
        last_assistant = str((session.meta or {}).get("last_assistant") or "")
    # checkpoint 只保留摘要与结构化事实，并对凭据/令牌等做脱敏
    last_assistant = str(redact(last_assistant))
    summary = _one_line(last_assistant, MAX_TEXT)
    if not summary:
        summary = _one_line(
            f"会话 {session.title} 更新（{reason or 'sync'}）", 300
        )
    summary = str(redact(summary))

    interactions = (
        await db.execute(
            select(BuildInteraction)
            .where(BuildInteraction.session_id == session.id)
            .order_by(BuildInteraction.created_at.desc(), BuildInteraction.id.desc())
            .limit(20)
        )
    ).scalars().all()
    interaction_rows = []
    for item in reversed(list(interactions)):
        payload = _as_dict(item.payload)
        interaction_rows.append(
            {
                "id": str(item.id),
                "kind": item.kind,
                "status": item.status,
                "run_id": str(item.run_id) if item.run_id else None,
                "human_action": _one_line(
                    payload.get("human_action")
                    or (payload.get("details") or {}).get("summary")
                    or payload.get("toolName")
                    or "",
                    300,
                ),
            }
        )

    artifacts = (
        await db.execute(
            select(Artifact)
            .where(Artifact.session_id == session.id, Artifact.deleted_at.is_(None))
            .order_by(Artifact.created_at.desc())
            .limit(MAX_ARTIFACTS)
        )
    ).scalars().all()
    window_start = events[0].created_at if events else None
    if window_start is not None and window_start.tzinfo is None:
        window_start = window_start.replace(tzinfo=timezone.utc)
    artifact_rows = []
    changed_files: list[str] = []
    for item in artifacts:
        created = item.created_at
        if created is not None and created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        artifact_rows.append(
            {
                "id": str(item.id),
                "path": item.path,
                "title": item.title,
                "size": item.size,
                "sha256": item.sha256,
            }
        )
        if from_seq <= 0 or (window_start is not None and created is not None and created >= window_start):
            changed_files.append(item.path)
    changed_files = changed_files[:30]

    run_obj: Optional[BuildRun] = None
    if run_id is not None:
        run_obj = await db.get(BuildRun, run_id)
    elif events and events[-1].run_id is not None:
        run_obj = await db.get(BuildRun, events[-1].run_id)
    run_info = None
    if run_obj is not None:
        run_info = {
            "id": str(run_obj.id),
            "status": run_obj.status,
            "error": str(getattr(run_obj, "error", "") or "")[:500],
        }

    payload: dict[str, Any] = {
        "reason": reason,
        "session_title": session.title,
        "session_status": session.status,
        "from_seq": int(from_seq),
        "to_seq": int(to_seq),
        "user_prompts": [redact(item) for item in extracted["prompts"]],
        "assistant_messages": len(extracted["assistants"]),
        "last_assistant": last_assistant[:MAX_TEXT],
        "tool_calls": extracted["tool_calls"],
        "tests": extracted["tests"],
        "errors": extracted["errors"],
        "event_types": extracted["event_types"],
        "artifacts": artifact_rows,
        "changed_files": changed_files,
        "interactions": interaction_rows,
        "run": run_info,
    }
    payload = redact(payload)
    return summary, payload


async def process_job(
    db: AsyncSession,
    job: PaProjectJob,
    *,
    llm_call: Any = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    if job.kind == "llm_summary":
        from . import project_llm  # noqa: PLC0415

        return await project_llm.process_llm_job(
            db, job, llm_call=llm_call, now=now
        )
    if job.kind == "understanding_distill":
        from . import understanding_distill  # noqa: PLC0415

        return await understanding_distill.process_distill_job(
            db, job, llm_call=llm_call, now=now
        )
    if job.kind == "review":
        return await _process_review_job(db, job)
    if job.kind != "checkpoint":
        job.status = "done"
        job.finished_at = _now()
        await db.commit()
        return {"job_id": str(job.id), "kind": job.kind, "status": "skipped"}
    payload = _as_dict(job.payload)
    session_uuid = job.session_id
    if session_uuid is None and payload.get("session_id"):
        try:
            session_uuid = UUID(str(payload["session_id"]))
        except ValueError:
            session_uuid = None
    if session_uuid is None:
        job.status = "failed"
        job.finished_at = _now()
        job.last_error = "checkpoint job 缺少 session_id"
        await db.commit()
        return {"job_id": str(job.id), "status": "failed", "error": job.last_error}
    session = await db.get(BuildSession, session_uuid)
    if session is None:
        job.status = "done"
        job.finished_at = _now()
        await db.commit()
        return {"job_id": str(job.id), "status": "skipped", "reason": "session_missing"}
    try:
        to_seq = int(payload.get("to_seq") or 0)
        if to_seq <= 0:
            to_seq = int(
                (
                    await db.execute(
                        select(func.coalesce(func.max(BuildEvent.seq), 0)).where(
                            BuildEvent.session_id == session.id
                        )
                    )
                ).scalar_one()
                or 0
            )
        from_seq = await _previous_checkpoint_to_seq(db, session.workspace_id, session.id)
        if to_seq <= from_seq:
            job.status = "done"
            job.finished_at = _now()
            await db.commit()
            return {"job_id": str(job.id), "status": "skipped", "reason": "no_new_events"}
        run_uuid: Optional[UUID] = None
        raw_run = payload.get("run_id")
        if raw_run:
            try:
                run_uuid = UUID(str(raw_run))
            except ValueError:
                run_uuid = None
        summary, checkpoint_payload = await extract_checkpoint(
            db,
            session,
            from_seq=from_seq,
            to_seq=to_seq,
            reason=str(payload.get("reason") or ""),
            run_id=run_uuid,
        )
        source = {
            "session_id": str(session.id),
            "from_seq": from_seq,
            "to_seq": to_seq,
            "run_id": str(run_uuid) if run_uuid else None,
            "reason": str(payload.get("reason") or ""),
            "workspace_id": str(session.workspace_id),
        }
        surface = session_surface(session)
        if surface:
            source["surface"] = surface
        task_id = None
        from .service import resolve_active_task  # noqa: PLC0415

        task = await resolve_active_task(db, session)
        if task is not None:
            task_id = task.id
        row, _state = await project_state.append_project_log(
            db,
            workspace_id=session.workspace_id,
            user_id=session.user_id,
            tenant_id=session.tenant_id,
            session_id=session.id,
            run_id=run_uuid,
            task_id=task_id,
            kind="checkpoint",
            status="applied",
            summary=summary,
            payload=checkpoint_payload,
            source=source,
            actor="system",
            dedupe_key=job.dedupe_key,
        )
        job.status = "done"
        job.finished_at = _now()
        job.last_error = None
        await db.commit()
        try:
            from . import project_llm  # noqa: PLC0415

            await project_llm.maybe_enqueue_summary(db, session)
        except Exception as exc:  # noqa: BLE001 摘要调度失败不影响确定性 checkpoint
            config_logger.warning("pa llm summary scheduling skipped: %s", exc)
        try:
            from . import understanding_distill  # noqa: PLC0415

            await understanding_distill.maybe_enqueue_distill(db, session)
        except Exception as exc:  # noqa: BLE001 理解蒸馏调度失败不影响确定性 checkpoint
            config_logger.warning("pa understanding distill scheduling skipped: %s", exc)
        try:
            await maybe_enqueue_periodic_review(db, session)
        except Exception as exc:  # noqa: BLE001
            config_logger.warning("pa periodic review scheduling skipped: %s", exc)
        try:
            from .project_followup import maybe_scan_session_followups  # noqa: PLC0415

            await maybe_scan_session_followups(db, session)
        except Exception as exc:  # noqa: BLE001
            config_logger.warning("pa project followups skipped: %s", exc)
        return {
            "job_id": str(job.id),
            "status": "done",
            "log_id": int(row.id),
            "session_id": str(session.id),
        }
    except Exception as exc:  # noqa: BLE001
        await db.rollback()
        job = await db.get(PaProjectJob, job.id)
        if job is None:
            return {"job_id": "?", "status": "failed", "error": str(exc)}
        from src.jobs.queue import fail_row  # noqa: PLC0415

        job = await fail_row(
            db, PaProjectJob, job, exc, now=_now(), backoff_fn=_backoff_seconds
        )
        return {"job_id": str(job.id), "status": job.status, "error": job.last_error}


async def _process_review_job(db: AsyncSession, job: PaProjectJob) -> dict[str, Any]:
    from src.models import BuildWorkspace  # noqa: PLC0415
    from .project_review import generate_project_review  # noqa: PLC0415

    payload = _as_dict(job.payload)
    workspace = await db.get(BuildWorkspace, job.workspace_id)
    if workspace is None:
        job.status = "done"
        job.finished_at = _now()
        await db.commit()
        return {"job_id": str(job.id), "kind": "review", "status": "skipped", "reason": "workspace_missing"}
    try:
        user_id = int(job.user_id or workspace.user_id)
        row, _state, created = await generate_project_review(
            db,
            workspace=workspace,
            user_id=user_id,
            period=payload.get("period") or "daily",
            actor="system",
            updated_by=user_id,
        )
        job.status = "done"
        job.finished_at = _now()
        job.last_error = None
        await db.commit()
        return {
            "job_id": str(job.id),
            "kind": "review",
            "status": "done",
            "log_id": int(row.id),
            "created": created,
        }
    except Exception as exc:  # noqa: BLE001
        await db.rollback()
        job = await db.get(PaProjectJob, job.id)
        if job is None:
            return {"job_id": "?", "status": "failed", "error": str(exc)}
        from src.jobs.queue import fail_row  # noqa: PLC0415

        job = await fail_row(
            db, PaProjectJob, job, exc, now=_now(), backoff_fn=_backoff_seconds
        )
        return {"job_id": str(job.id), "kind": "review", "status": job.status, "error": job.last_error}


async def maybe_enqueue_periodic_review(
    db: AsyncSession, session: BuildSession
) -> Optional[PaProjectJob]:
    raw = os.environ.get("AMETRINE_PA_REVIEW_ENABLED")
    if raw is None or raw.strip().lower() in ("0", "false", "no", "off", ""):
        return None
    from .project_review import _period_key  # noqa: PLC0415

    period = os.environ.get("AMETRINE_PA_REVIEW_PERIOD", "daily")
    period_key = _period_key(period) or "daily"
    dedupe_key = f"review:{period_key}"
    existing = (
        await db.execute(
            select(PaProjectJob).where(
                PaProjectJob.workspace_id == session.workspace_id,
                PaProjectJob.dedupe_key == dedupe_key,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return None
    existing_log = (
        await db.execute(
            select(PaProjectLog.id).where(
                PaProjectLog.workspace_id == session.workspace_id,
                PaProjectLog.dedupe_key == f"review:{period_key}",
            )
        )
    ).scalar_one_or_none()
    if existing_log is not None:
        return None
    return await enqueue_project_job(
        db,
        workspace_id=session.workspace_id,
        session_id=session.id,
        user_id=session.user_id,
        kind="review",
        dedupe_key=dedupe_key,
        payload={"period": period},
    )


async def run_due_jobs(
    db: AsyncSession, *, now: Optional[datetime] = None, limit: int = 10
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for _ in range(max(1, int(limit))):
        job = await claim_next_job(db, now=now)
        if job is None:
            break
        results.append(await process_job(db, job, now=now))
    return results


async def project_sync_startup() -> dict[str, Any]:
    from src.client import async_session  # noqa: PLC0415
    from src.rls import rls_bypass  # noqa: PLC0415

    async with async_session() as db:
        with rls_bypass():
            recovered = await recover_stale_jobs(db, stale_seconds=0)
    return {"recovered": recovered}


async def project_sync_loop() -> None:
    from src.client import async_session  # noqa: PLC0415
    from src.rls import rls_bypass  # noqa: PLC0415

    first = True
    while True:
        interval = _operator_interval()
        if interval <= 0:
            return
        if first:
            try:
                await project_sync_startup()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                config_logger.warning("project sync startup error: %s", exc)
            first = False
        await asyncio.sleep(interval)
        try:
            async with async_session() as db:
                with rls_bypass():
                    await recover_stale_jobs(db, stale_seconds=600)
            # 每个 job 独立 session，避免一个 job 失败回滚拖累其他
            async with async_session() as db:
                with rls_bypass():
                    results = await run_due_jobs(db, limit=10)
            for item in results:
                if item.get("status") == "failed":
                    config_logger.warning("project sync job failed: %s", item)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            config_logger.warning("project sync loop error: %s", exc)
