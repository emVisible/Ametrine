"""Build ↔ PA 桥接钩子：所有 Build 会话都同步项目 checkpoint 与注意力。

不依赖 `session.task_id`：没有 PA 任务的普通 Build 会话也会生成项目日志、
审批/提问进入统一注意力；有关联任务时保留旧 task 事件兼容。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional
from uuid import UUID

from sqlalchemy import select

from src.client import async_session
from src.middleware.logger import config_logger
from src.models import (
    BuildInteraction,
    BuildSession,
    PaAttention,
    PaTask,
    User,
)

from . import project_sync
from .service import PaTaskService, resolve_active_task


def _build_attention_payload(interaction: BuildInteraction) -> dict[str, Any]:
    payload = interaction.payload or {}
    if interaction.kind == "approval":
        details = payload.get("details") if isinstance(payload.get("details"), dict) else {}
        summary = str(details.get("summary") or payload.get("toolName") or "操作需要审批")
        name = str(details.get("name") or payload.get("toolName") or "tool")
        return {
            "kind": "approval",
            "human_action": f"批准执行 {name}：{summary}"[:2000],
            "details": payload,
            "options": [
                {"value": "allowed-once", "label": "允许一次"},
                {"value": "rejected", "label": "拒绝"},
            ],
        }
    questions = payload.get("questions") if isinstance(payload.get("questions"), list) else []
    first = questions[0] if questions and isinstance(questions[0], dict) else {}
    options = first.get("options") if isinstance(first.get("options"), list) else []
    return {
        "kind": "question",
        "human_action": str(first.get("question") or "模型有一个问题需要你回答")[:2000],
        "details": payload,
        "options": options[:20],
    }


async def _task_for_session(db: Any, session: BuildSession) -> Optional[PaTask]:
    return await resolve_active_task(db, session)


async def _session(db: Any, session_id: UUID | str) -> Optional[BuildSession]:
    try:
        sid = UUID(str(session_id))
    except ValueError:
        return None
    return await db.get(BuildSession, sid)


async def on_interaction_created(session_id: UUID | str, interaction: BuildInteraction) -> None:
    try:
        async with async_session() as db:
            session = await _session(db, session_id)
            if session is None:
                return
            existing = (
                await db.execute(
                    select(PaAttention).where(
                        PaAttention.reply_to == str(interaction.id)
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                return
            task = await _task_for_session(db, session)
            service = PaTaskService(db)
            spec = _build_attention_payload(interaction)
            await service._create_attention_row(
                task,
                kind=spec["kind"],
                human_action=spec["human_action"],
                details=spec["details"],
                options=spec["options"],
                reply_to=str(interaction.id),
                user_id=session.user_id,
                workspace_id=session.workspace_id,
                session_id=session.id,
                title=task.title if task is not None else session.title,
            )
    except Exception as exc:  # noqa: BLE001 桥接失败不影响 Build 审批/提问主流程
        config_logger.warning("pa bridge on_interaction_created failed: %s", exc)


async def on_interaction_answered(
    session_id: UUID | str, interaction: BuildInteraction, response: dict[str, Any]
) -> None:
    try:
        async with async_session() as db:
            row = (
                await db.execute(
                    select(PaAttention).where(PaAttention.reply_to == str(interaction.id))
                )
            ).scalar_one_or_none()
            if row is None:
                return
            await PaTaskService(db).mark_attention_answered(row.id, response)
    except Exception as exc:  # noqa: BLE001
        config_logger.warning("pa bridge on_interaction_answered failed: %s", exc)


async def on_interaction_closed(
    session_id: UUID | str,
    interaction_id: UUID | str,
    *,
    status: str = "cancelled",
) -> None:
    try:
        async with async_session() as db:
            row = (
                await db.execute(
                    select(PaAttention).where(PaAttention.reply_to == str(interaction_id))
                )
            ).scalar_one_or_none()
            if row is None:
                return
            await PaTaskService(db).mark_attention_closed(
                row.id,
                status="expired" if status == "timed_out" else "cancelled",
                response={"build_status": status},
            )
    except Exception as exc:  # noqa: BLE001
        config_logger.warning("pa bridge on_interaction_closed failed: %s", exc)


async def on_run_finished(
    session_id: UUID | str,
    run_id: UUID | str | None,
    *,
    status: str,
    error: str | None = None,
    supervisor: Any = None,
) -> None:
    try:
        async with async_session() as db:
            session = await _session(db, session_id)
            if session is None:
                return
            service = PaTaskService(db)
            task = await _task_for_session(db, session)
            if task is not None:
                await service.record_run_finished(
                    session_id, run_id, status=status, error=error
                )
            job = await project_sync.enqueue_checkpoint_for_session(
                db, session, reason=f"run:{status}", run_id=run_id
            )
            _ = job
            task = await _task_for_session(db, session)
            if task is not None and supervisor is not None:
                user = await db.get(User, task.user_id)
                if user is not None:
                    await service.drain_queued_tasks(user, supervisor=supervisor)
    except Exception as exc:  # noqa: BLE001
        config_logger.warning("pa bridge on_run_finished failed: %s", exc)


async def on_job_event(
    session_id: UUID | str,
    event_type: str,
    data: dict[str, Any],
    *,
    supervisor: Any = None,
) -> None:
    """后台 job 占槽：所有会话触发 checkpoint；有关联任务时同步占槽计数。"""
    try:
        job_id = str(data.get("jobId") or data.get("job_id") or "")
        async with async_session() as db:
            session = await _session(db, session_id)
            if session is None:
                return
            service = PaTaskService(db)
            task = await _task_for_session(db, session)
            if task is not None and job_id:
                meta = dict(task.meta or {})
                holders = list(meta.get("running_job_ids") or [])
                if event_type == "job/registered":
                    if job_id not in holders:
                        holders.append(job_id)
                elif event_type == "job/settled":
                    holders = [item for item in holders if item != job_id]
                meta["running_job_ids"] = holders
                meta["running_jobs"] = len(holders)
                task.meta = meta
                await db.commit()
                await service._append_event(
                    task.id,
                    "task/job",
                    {"event": event_type, "job_id": job_id, "running_jobs": len(holders)},
                )
                await service._refresh_stage(task, reason=f"job:{event_type}")
            if event_type in ("job/registered", "job/settled"):
                await project_sync.enqueue_checkpoint_for_session(
                    db, session, reason=f"job:{event_type}"
                )
            if event_type == "job/settled" and task is not None and supervisor is not None:
                user = await db.get(User, task.user_id)
                if user is not None:
                    await service.drain_queued_tasks(user, supervisor=supervisor)
    except Exception as exc:  # noqa: BLE001
        config_logger.warning("pa bridge on_job_event failed: %s", exc)


async def on_session_cancelled(
    session_id: UUID | str, reason: str = "用户取消", *, supervisor: Any = None
) -> None:
    try:
        async with async_session() as db:
            session = await _session(db, session_id)
            if session is None:
                return
            task = await _task_for_session(db, session)
            service = PaTaskService(db)
            pending = (
                await db.execute(
                    select(PaAttention).where(
                        PaAttention.status == "pending",
                        (
                            (PaAttention.session_id == session.id)
                            if task is None
                            else (PaAttention.task_id == task.id)
                        ),
                    )
                )
            ).scalars().all()
            for row in pending:
                await service.mark_attention_closed(
                    row.id, status="cancelled", response={"reason": reason}
                )
            if task is not None:
                meta = dict(task.meta or {})
                if meta.get("control_stopped"):
                    await service._refresh_stage(task, reason="session_cancelled")
                else:
                    meta["control_stopped"] = True
                    meta["awaiting_new_report"] = False
                    meta["running_jobs"] = 0
                    meta["running_job_ids"] = []
                    task.meta = meta
                    task.ended_at = task.ended_at or datetime.now(timezone.utc)
                    task.stage = "cancelled"
                    await db.commit()
                    await service._append_event(
                        task.id, "task/cancelled", {"reason": reason, "source": "build"}
                    )
                    await service._refresh_stage(task, reason="session_cancelled")
            await project_sync.enqueue_checkpoint_for_session(
                db, session, reason="cancelled"
            )
            if task is not None and supervisor is not None:
                user = await db.get(User, task.user_id)
                if user is not None:
                    await service.drain_queued_tasks(user, supervisor=supervisor)
    except Exception as exc:  # noqa: BLE001
        config_logger.warning("pa bridge on_session_cancelled failed: %s", exc)


async def on_session_interrupted(session_id: UUID | str, reason: str) -> None:
    try:
        async with async_session() as db:
            session = await _session(db, session_id)
            if session is None:
                return
            task = await _task_for_session(db, session)
            service = PaTaskService(db)
            pending = (
                await db.execute(
                    select(PaAttention).where(
                        PaAttention.status == "pending",
                        (
                            (PaAttention.session_id == session.id)
                            if task is None
                            else (PaAttention.task_id == task.id)
                        ),
                    )
                )
            ).scalars().all()
            for row in pending:
                await service.mark_attention_closed(
                    row.id, status="cancelled", response={"reason": reason}
                )
            if task is not None:
                await service._append_event(
                    task.id, "task/interrupted", {"reason": reason}
                )
                await service._refresh_stage(task, reason="session_interrupted")
            await project_sync.enqueue_checkpoint_for_session(
                db, session, reason="interrupted"
            )
    except Exception as exc:  # noqa: BLE001
        config_logger.warning("pa bridge on_session_interrupted failed: %s", exc)
