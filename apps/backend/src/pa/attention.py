"""PA attention 职责：由 PaTaskService facade 组合。"""

from __future__ import annotations

import difflib
import functools
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from uuid import UUID, uuid4

import anyio
from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.build import lock
from src.build import projects as build_projects
from src.inference import bindings as inference_bindings
from src.models import (
    Artifact,
    BuildEvent,
    BuildRun,
    BuildSession,
    BuildWorkspace,
    PaAttention,
    PaEffect,
    PaEvidence,
    PaNotification,
    PaProjectLog,
    PaPromptVersion,
    PaTask,
    PaTaskEvent,
    PaTaskInput,
    PaTaskReport,
    PluginAudit,
    User,
)
from src.user.auth.service import is_admin
from src.user.preferences import apply_memory_preferences_to_prompt

from . import project_state, worktree
from .delivery import contract_prompt_lines, resolve_contract, run_preflight
from .export import parse_export_records, redact, replay_summary
from .dto import (
    AttentionRespondIn,
    AttentionToolIn,
    ContextReadIn,
    EvidenceIn,
    AmyMemoryIn,
    AmyProposeIn,
    PromptPreviewIn,
    PromptRollbackIn,
    PromptVersionIn,
    TaskControlIn,
    TaskNetworkIn,
    TaskReportIn,
    TaskSpecIn,
)

from .common import (
    TERMINAL_STAGES,
    DEFAULT_TASK_ACCEPTANCE,
    DEFAULT_PA_WORKER_SLOTS,
    DEFAULT_EFFECT_BACKOFF_SECONDS,
    RETRYABLE_HTTP,
    _now,
    _iso,
    resolve_active_task,
    _env_int,
    worker_slots,
    effect_backoff_seconds,
    is_retryable_error,
    _uuid,
    _clean_lines,
    _normalize_task_network,
    _task_prompt,
    render_prompt_content,
    serialize_prompt_version,
    serialize_task_event,
    serialize_input,
    serialize_report,
    serialize_attention,
    serialize_evidence,
    serialize_effect,
    serialize_notification,
)


class AttentionMixin:
    async def _ensure_notification(
        self,
        *,
        user_id: int,
        task_id: UUID | None,
        attention_id: UUID | None,
        kind: str,
        dedupe_key: str,
        title: str,
        body: str,
        payload: dict[str, Any],
    ) -> PaNotification:
        existing = (
            await self.db.execute(
                select(PaNotification).where(PaNotification.dedupe_key == dedupe_key)
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing
        row = PaNotification(
            user_id=user_id,
            task_id=task_id,
            attention_id=attention_id,
            kind=kind,
            dedupe_key=dedupe_key[:255],
            status="pending",
            title=title[:200],
            body=body,
            payload=payload,
        )
        self.db.add(row)
        await self.db.flush()
        return row

    async def _withdraw_notification(self, dedupe_key: str) -> None:
        row = (
            await self.db.execute(
                select(PaNotification).where(PaNotification.dedupe_key == dedupe_key)
            )
        ).scalar_one_or_none()
        if row is not None and row.status == "pending":
            row.status = "withdrawn"
            row.updated_at = _now()

    async def _create_attention_row(
        self,
        task: PaTask | None = None,
        *,
        kind: str,
        human_action: str,
        details: dict[str, Any] | None = None,
        options: list[Any] | None = None,
        reply_to: str | None = None,
        expires_at: datetime | None = None,
        user_id: int | None = None,
        workspace_id: UUID | None = None,
        session_id: UUID | None = None,
        title: str | None = None,
        commit: bool = True,
    ) -> PaAttention:
        owner_id = task.user_id if task is not None else user_id
        if owner_id is None:
            raise ValueError("attention 需要 user_id 或 task")
        row = PaAttention(
            task_id=task.id if task is not None else None,
            workspace_id=(
                workspace_id
                if workspace_id is not None
                else (
                    (task.project_ref or {}).get("workspace_id")
                    if task is not None
                    else None
                )
            ),
            session_id=session_id if session_id is not None else (
                task.build_session_id if task is not None else None
            ),
            user_id=owner_id,
            kind=kind[:32],
            human_action=(human_action or "").strip()[:4000] or "需要你的决定",
            details=dict(details or {}),
            options=list(options or []),
            status="pending",
            reply_to=reply_to,
            expires_at=expires_at,
        )
        # task.project_ref 里的 workspace_id 是字符串；仅在确实是 UUID 时转换
        if isinstance(row.workspace_id, str):
            try:
                row.workspace_id = UUID(row.workspace_id)
            except ValueError:
                row.workspace_id = None
        self.db.add(row)
        await self.db.commit()
        await self.db.refresh(row)
        if task is not None:
            await self._append_event(
                task.id, "task/attention", {"attention": serialize_attention(row)}
            )
        await self._ensure_notification(
            user_id=owner_id,
            task_id=task.id if task is not None else None,
            attention_id=row.id,
            kind=f"attention:{row.kind}",
            dedupe_key=f"attention:{row.id}",
            title=f"需要你：{(title or (task.title if task is not None else '会话'))[:180]}",
            body=row.human_action,
            payload={
                "task_id": str(task.id) if task is not None else None,
                "workspace_id": str(row.workspace_id) if row.workspace_id else None,
                "session_id": str(row.session_id) if row.session_id else None,
                "attention_id": str(row.id),
                "kind": row.kind,
            },
        )
        if commit:
            await self.db.commit()
            if task is not None:
                await self._refresh_stage(task, reason="attention_created")
        return row

    async def create_attention(
        self,
        task: PaTask,
        data: AttentionToolIn | dict[str, Any],
    ) -> dict[str, Any]:
        payload = data if isinstance(data, AttentionToolIn) else AttentionToolIn.model_validate(data)
        row = await self._create_attention_row(
            task,
            kind=payload.kind,
            human_action=payload.human_action,
            details=payload.details,
            options=payload.options,
            reply_to=payload.reply_to,
            expires_at=payload.expires_at,
        )
        return serialize_attention(row)

    async def list_attention(
        self,
        user: User,
        *,
        status: str | None = None,
        task_id: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        limit = max(1, min(int(limit), 200))
        conds = [PaAttention.user_id == user.id]
        if status:
            conds.append(PaAttention.status == status)
        if task_id:
            conds.append(PaAttention.task_id == _uuid(task_id, "任务"))
        rows = (
            await self.db.execute(
                select(PaAttention)
                .where(*conds)
                .order_by(PaAttention.created_at.desc())
                .limit(limit)
            )
        ).scalars().all()
        tasks: dict[UUID, PaTask] = {}
        task_ids = {row.task_id for row in rows if row.task_id is not None}
        if task_ids:
            task_rows = (
                await self.db.execute(select(PaTask).where(PaTask.id.in_(task_ids)))
            ).scalars().all()
            tasks = {row.id: row for row in task_rows}
        workspace_ids = {row.workspace_id for row in rows if row.workspace_id is not None}
        for task in tasks.values():
            raw = (task.project_ref or {}).get("workspace_id")
            if raw:
                try:
                    workspace_ids.add(UUID(str(raw)))
                except ValueError:
                    pass
        workspaces: dict[UUID, BuildWorkspace] = {}
        if workspace_ids:
            ws_rows = (
                await self.db.execute(
                    select(BuildWorkspace).where(BuildWorkspace.id.in_(workspace_ids))
                )
            ).scalars().all()
            workspaces = {row.id: row for row in ws_rows}
        session_ids = {row.session_id for row in rows if row.session_id is not None}
        for task in tasks.values():
            if task.build_session_id is not None:
                session_ids.add(task.build_session_id)
        sessions: dict[UUID, BuildSession] = {}
        if session_ids:
            ss_rows = (
                await self.db.execute(
                    select(BuildSession).where(BuildSession.id.in_(session_ids))
                )
            ).scalars().all()
            sessions = {row.id: row for row in ss_rows}
        items = []
        for row in rows:
            out = serialize_attention(row)
            task = tasks.get(row.task_id) if row.task_id else None
            if task is not None:
                out["task_title"] = task.title
                out["task_stage"] = task.stage
                out["build_session_id"] = str(task.build_session_id) if task.build_session_id else None
                out["source_type"] = "task"
            else:
                out["source_type"] = "session"
            ws_id = row.workspace_id
            if ws_id is None and task is not None:
                raw = (task.project_ref or {}).get("workspace_id")
                if raw:
                    try:
                        ws_id = UUID(str(raw))
                    except ValueError:
                        ws_id = None
            workspace = workspaces.get(ws_id) if ws_id else None
            if workspace is not None:
                out["workspace_id"] = str(workspace.id)
                out["project_name"] = workspace.name
            session_id = row.session_id or (task.build_session_id if task is not None else None)
            session = sessions.get(session_id) if session_id else None
            if session is not None:
                out["session_id"] = str(session.id)
                out["session_title"] = session.title
                if out.get("build_session_id") is None:
                    out["build_session_id"] = str(session.id)
                if out.get("task_stage") is None:
                    out["task_stage"] = session.status
            items.append(out)
        return {"items": items, "total": len(items)}

    async def attention_summary(
        self,
        user: User,
        *,
        days: int = 7,
        receipts_limit: int = 20,
    ) -> dict[str, Any]:
        """审批减负指标与最近回执：只看当前用户的 PaAttention 行，不新增表。"""
        window_days = max(1, min(int(days), 30))
        limit = max(1, min(int(receipts_limit), 50))
        rows = (
            await self.db.execute(
                select(PaAttention).where(PaAttention.user_id == user.id)
            )
        ).scalars().all()
        now = _now()
        since = now - timedelta(days=window_days)
        pending = [row for row in rows if row.status == "pending"]
        pending_by_kind: dict[str, int] = {}
        for row in pending:
            pending_by_kind[row.kind] = pending_by_kind.get(row.kind, 0) + 1
        recent = [
            row
            for row in rows
            if row.status != "pending"
            and row.answered_at is not None
            and row.answered_at >= since
        ]
        approvals = [row for row in recent if row.kind == "approval"]
        outcomes = {"allowed-once": 0, "rejected": 0, "cancelled": 0}
        durations: list[float] = []
        for row in approvals:
            outcome = str((row.response or {}).get("outcome") or "")
            if outcome in outcomes:
                outcomes[outcome] += 1
            if row.created_at is not None and row.answered_at is not None:
                try:
                    durations.append(
                        max(0.0, (row.answered_at - row.created_at).total_seconds())
                    )
                except TypeError:
                    # 防御 naive/aware 混用（正常 Postgres 均为 aware）
                    durations.append(
                        max(
                            0.0,
                            (
                                row.answered_at.replace(tzinfo=None)
                                - row.created_at.replace(tzinfo=None)
                            ).total_seconds(),
                        )
                    )
        median: float | None = None
        if durations:
            ordered = sorted(durations)
            mid = len(ordered) // 2
            median = round(
                ordered[mid]
                if len(ordered) % 2
                else (ordered[mid - 1] + ordered[mid]) / 2,
                2,
            )
        listed = await self.list_attention(user, limit=200)
        receipts = [
            item for item in listed["items"] if item.get("status") != "pending"
        ][:limit]
        return {
            "window_days": window_days,
            "metrics": {
                "pending_total": len(pending),
                "pending_by_kind": pending_by_kind,
                "resolved_window": len(recent),
                "approval_resolved_window": len(approvals),
                "approval_outcomes_window": outcomes,
                "median_approval_response_seconds_window": median,
            },
            "receipts": receipts,
        }

    async def mark_attention_answered(
        self,
        attention_id: UUID | str,
        response: dict[str, Any],
    ) -> dict[str, Any] | None:
        aid = _uuid(attention_id, "注意力")
        row = await self.db.get(PaAttention, aid)
        if row is None:
            return None
        if row.status == "answered":
            return serialize_attention(row)
        row.status = "answered"
        row.response = response
        row.answered_at = _now()
        await self._withdraw_notification(f"attention:{row.id}")
        task = await self.db.get(PaTask, row.task_id) if row.task_id else None
        if task is not None:
            await self._append_event(
                task.id,
                "task/attention_answered",
                {"attention_id": str(row.id), "kind": row.kind, "response": response},
            )
            await self._refresh_stage(task, reason="attention_answered")
            await self._enqueue_memory_reflect(
                task, attention_id=str(row.id), source_kind="attention"
            )
        else:
            await self.db.commit()
        return serialize_attention(row)

    async def mark_attention_closed(
        self,
        attention_id: UUID | str,
        *,
        status: str = "cancelled",
        response: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        aid = _uuid(attention_id, "注意力")
        row = await self.db.get(PaAttention, aid)
        if row is None or row.status != "pending":
            return serialize_attention(row) if row else None
        row.status = status if status in ("expired", "cancelled") else "cancelled"
        row.response = response or {}
        row.answered_at = _now()
        await self._withdraw_notification(f"attention:{row.id}")
        task = await self.db.get(PaTask, row.task_id) if row.task_id else None
        if task is not None:
            await self._append_event(
                task.id,
                "task/attention_closed",
                {"attention_id": str(row.id), "kind": row.kind, "status": row.status},
            )
            await self._refresh_stage(task, reason=f"attention_{row.status}")
        else:
            await self.db.commit()
        return serialize_attention(row)

    @staticmethod
    def _normalize_attention_response(
        row: PaAttention, body: AttentionRespondIn
    ) -> dict[str, Any]:
        resp = dict(body.response or {})
        if row.kind == "approval":
            outcome = body.outcome or resp.get("outcome") or body.option
            aliases = {
                "allow": "allowed-once",
                "allowed": "allowed-once",
                "允许": "allowed-once",
                "允许一次": "allowed-once",
                "reject": "rejected",
                "deny": "rejected",
                "拒绝": "rejected",
                "cancel": "cancelled",
                "取消": "cancelled",
            }
            outcome = aliases.get(str(outcome), outcome)
            if outcome not in ("allowed-once", "rejected", "cancelled"):
                raise HTTPException(
                    status_code=422,
                    detail="审批结果只能是 allowed-once / rejected / cancelled",
                )
            return {"outcome": outcome}
        if row.kind == "question":
            if resp.get("cancelled") is True or body.option == "cancelled":
                return {"cancelled": True}
            answers = resp.get("answers") if isinstance(resp.get("answers"), list) else None
            if answers is None and body.answers is not None:
                answers = body.answers
            if answers is None:
                questions = (row.details or {}).get("questions") or []
                first = questions[0] if questions and isinstance(questions[0], dict) else {}
                qid = str(first.get("id") or "q0")
                value = body.answer if body.answer is not None else body.option
                if value is None:
                    raise HTTPException(status_code=422, detail="回答需要 answers 或 answer")
                if body.option:
                    answers = [{"id": qid, "selected": [body.option]}]
                else:
                    answers = [{"id": qid, "selected": [], "custom": str(value)}]
            return {"answers": answers}
        return resp

    async def respond_attention(
        self,
        user: User,
        attention_id: str,
        body: AttentionRespondIn,
        *,
        supervisor: Any = None,
    ) -> dict[str, Any]:
        aid = _uuid(attention_id, "注意力")
        row = await self.db.get(PaAttention, aid)
        if row is None or row.user_id != user.id:
            raise HTTPException(status_code=404, detail="注意力不存在")
        if row.status != "pending":
            raise HTTPException(status_code=409, detail="该注意力已处理")
        task = await self.db.get(PaTask, row.task_id) if row.task_id else None
        if row.task_id and task is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        session_id = row.session_id or (task.build_session_id if task is not None else None)
        if row.reply_to and session_id:
            from src.build.dsh import get_supervisor  # noqa: PLC0415

            if supervisor is None:
                supervisor = get_supervisor()
            normalized = self._normalize_attention_response(row, body)
            try:
                await supervisor.respond_interaction(
                    user, str(session_id), row.reply_to, normalized
                )
            except RuntimeError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            await self.db.refresh(row)
            if row.status == "pending":
                # hook 没跑（例如旧路径或测试）时补一次落库
                await self.mark_attention_answered(row.id, normalized)
                await self.db.refresh(row)
            return serialize_attention(row)
        response = dict(body.response or {})
        if body.outcome:
            response["outcome"] = body.outcome
        if body.option:
            response["option"] = body.option
        if body.answer is not None:
            response["answer"] = body.answer
        if body.answers is not None:
            response["answers"] = body.answers
        out = await self.mark_attention_answered(row.id, response)
        return out or serialize_attention(row)

    async def list_notifications(
        self, user: User, *, status: str | None = None, limit: int = 100
    ) -> dict[str, Any]:
        limit = max(1, min(int(limit), 200))
        conds = [PaNotification.user_id == user.id]
        if status:
            conds.append(PaNotification.status == status)
        rows = (
            await self.db.execute(
                select(PaNotification)
                .where(*conds)
                .order_by(PaNotification.created_at.desc())
                .limit(limit)
            )
        ).scalars().all()
        return {"items": [serialize_notification(row) for row in rows], "total": len(rows)}

    async def withdraw_notification(self, user: User, notification_id: str) -> dict[str, Any]:
        nid = _uuid(notification_id, "通知")
        row = await self.db.get(PaNotification, nid)
        if row is None or row.user_id != user.id:
            raise HTTPException(status_code=404, detail="通知不存在")
        if row.status == "pending":
            row.status = "withdrawn"
            row.updated_at = _now()
            await self.db.commit()
        return serialize_notification(row)
