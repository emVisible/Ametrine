"""Build ↔ PA 桥接钩子：不改 Build 事件语义，只把任务相关事实投影到 PA 台账。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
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

from .service import PaTaskService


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


async def on_interaction_created(session_id: UUID | str, interaction: BuildInteraction) -> None:
    try:
        async with async_session() as db:
            session = await db.get(BuildSession, UUID(str(session_id)))
            if session is None or not getattr(session, "task_id", None):
                return
            task = await db.get(PaTask, session.task_id)
            if task is None:
                return
            existing = (
                await db.execute(
                    select(PaAttention).where(
                        PaAttention.task_id == task.id,
                        PaAttention.reply_to == str(interaction.id),
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                return
            service = PaTaskService(db)
            spec = _build_attention_payload(interaction)
            await service._create_attention_row(
                task,
                kind=spec["kind"],
                human_action=spec["human_action"],
                details=spec["details"],
                options=spec["options"],
                reply_to=str(interaction.id),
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
            service = PaTaskService(db)
            await service.record_run_finished(
                session_id, run_id, status=status, error=error
            )
            session = await db.get(BuildSession, UUID(str(session_id)))
            task = (
                await db.get(PaTask, session.task_id)
                if session is not None and getattr(session, "task_id", None)
                else None
            )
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
    """后台 job 占槽：job/registered 占用，job/settled 释放并触发排队任务。"""
    try:
        job_id = str(data.get("jobId") or data.get("job_id") or "")
        if not job_id:
            return
        async with async_session() as db:
            session = await db.get(BuildSession, UUID(str(session_id)))
            if session is None or not getattr(session, "task_id", None):
                return
            task = await db.get(PaTask, session.task_id)
            if task is None:
                return
            service = PaTaskService(db)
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
            if event_type == "job/settled" and not holders and supervisor is not None:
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
            session = await db.get(BuildSession, UUID(str(session_id)))
            if session is None or not getattr(session, "task_id", None):
                return
            task = await db.get(PaTask, session.task_id)
            if task is None:
                return
            service = PaTaskService(db)
            for row in await service._pending_attentions(task.id):
                await service.mark_attention_closed(
                    row.id, status="cancelled", response={"reason": reason}
                )
            meta = dict(task.meta or {})
            if meta.get("control_stopped"):
                await service._refresh_stage(task, reason="session_cancelled")
                return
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
            if supervisor is not None:
                user = await db.get(User, task.user_id)
                if user is not None:
                    await service.drain_queued_tasks(user, supervisor=supervisor)
    except Exception as exc:  # noqa: BLE001
        config_logger.warning("pa bridge on_session_cancelled failed: %s", exc)


async def on_session_interrupted(session_id: UUID | str, reason: str) -> None:
    try:
        async with async_session() as db:
            session = await db.get(BuildSession, UUID(str(session_id)))
            if session is None or not getattr(session, "task_id", None):
                return
            task = await db.get(PaTask, session.task_id)
            if task is None:
                return
            service = PaTaskService(db)
            for row in await service._pending_attentions(task.id):
                await service.mark_attention_closed(
                    row.id, status="cancelled", response={"reason": reason}
                )
            await service._append_event(
                task.id, "task/interrupted", {"reason": reason}
            )
            await service._refresh_stage(task, reason="session_interrupted")
    except Exception as exc:  # noqa: BLE001
        config_logger.warning("pa bridge on_session_interrupted failed: %s", exc)
