"""PA work_items 职责：由 PaTaskService facade 组合。"""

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


class WorkItemsMixin:
    async def _load_task(self, user: User, task_id: str, *, lock: bool = False) -> PaTask:
        uid = _uuid(task_id, "任务")
        stmt = (
            select(PaTask)
            .where(PaTask.id == uid)
            .execution_options(populate_existing=True)
        )
        if lock:
            stmt = stmt.with_for_update()
        row = (await self.db.execute(stmt)).scalar_one_or_none()
        if row is None or row.user_id != user.id:
            raise HTTPException(status_code=404, detail="任务不存在")
        user_tid = getattr(user, "tenant_id", None)
        task_tid = getattr(row, "tenant_id", None)
        if user_tid is not None and task_tid is not None and int(task_tid) != int(user_tid):
            raise HTTPException(status_code=404, detail="任务不存在")
        return row

    async def _session_for(self, task: PaTask) -> BuildSession | None:
        sid = getattr(task, "session_id", None) or task.build_session_id
        if not sid:
            return None
        return await self.db.get(BuildSession, sid)

    async def _latest_report(self, task_id: UUID) -> PaTaskReport | None:
        """最新有效报告；历史 adapter 自动 ready 行不再视为完成，只作进度兼容。"""
        return (
            await self.db.execute(
                select(PaTaskReport)
                .where(
                    PaTaskReport.task_id == task_id,
                    PaTaskReport.source != "adapter",
                )
                .order_by(PaTaskReport.created_at.desc(), PaTaskReport.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def _pending_attentions(self, task_id: UUID) -> list[PaAttention]:
        return list(
            (
                await self.db.execute(
                    select(PaAttention)
                    .where(
                        PaAttention.task_id == task_id,
                        PaAttention.status == "pending",
                    )
                    .order_by(PaAttention.created_at.asc())
                )
            ).scalars().all()
        )

    async def _latest_input(self, task_id: UUID) -> PaTaskInput | None:
        return (
            await self.db.execute(
                select(PaTaskInput)
                .where(PaTaskInput.task_id == task_id)
                .order_by(PaTaskInput.created_at.desc(), PaTaskInput.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def _derive_stage(
        self,
        task: PaTask,
        session: BuildSession | None,
        latest_report: PaTaskReport | None,
        pending: list[PaAttention],
    ) -> str:
        if (task.meta or {}).get("control_stopped"):
            return "cancelled"
        if (task.meta or {}).get("manually_done"):
            return "done"
        if (task.meta or {}).get("prepare_failed"):
            return "failed"
        if pending:
            return "needs_you"
        if (task.meta or {}).get("recovering"):
            return "working"
        if session is not None and session.status == "interrupted":
            return "interrupted"
        latest_input = await self._latest_input(task.id)
        if latest_input is not None and latest_input.status == "failed":
            return "blocked"
        if (task.meta or {}).get("awaiting_new_report"):
            return "working"
        if session is not None and session.status in ("running", "waiting"):
            return "working"
        if latest_report is not None:
            state = latest_report.state
            if state == "waiting":
                if latest_report.attention_id:
                    att = await self.db.get(PaAttention, latest_report.attention_id)
                    if att is not None and att.status == "answered":
                        return "working"
                    if att is not None and att.status == "cancelled":
                        return "working"
                return "needs_you"
            if state == "progress":
                return "working"
            if state == "ready":
                return "review_ready"
            if state == "blocked":
                return "blocked"
            if state == "failed":
                return "failed"
            if state == "dropped":
                return "cancelled"
        if session is not None:
            if session.status == "failed":
                return "failed"
            if session.status in ("running", "waiting"):
                return "working"
            if session.status == "idle" and (task.meta or {}).get("had_run"):
                # run 已结束但适配层还没生成报告：仍算 working，等报告落账。
                return "working"
        return "queued"

    async def _refresh_stage(
        self,
        task: PaTask,
        *,
        reason: str | None = None,
        commit: bool = True,
    ) -> str:
        session = await self._session_for(task)
        latest_report = await self._latest_report(task.id)
        pending = await self._pending_attentions(task.id)
        new_stage = await self._derive_stage(task, session, latest_report, pending)
        old = task.stage
        if new_stage != old:
            task.stage = new_stage
            task.updated_at = _now()
            if new_stage in TERMINAL_STAGES and session is not None:
                meta = dict(session.meta or {})
                if str(meta.get("pa_active_task_id") or "") == str(task.id):
                    meta.pop("pa_active_task_id", None)
                    session.meta = meta
            await self._append_event(
                task.id,
                "task/stage",
                {
                    "from": old,
                    "to": new_stage,
                    "reason": reason or "",
                    "report_id": str(latest_report.id) if latest_report else None,
                },
                commit=False,
            )
            if commit:
                await self.db.commit()
                await self.db.refresh(task)
        elif commit:
            await self.db.commit()
        return new_stage

    @staticmethod
    def allowed_actions(stage: str, pending: list[PaAttention] | None = None) -> list[str]:
        pending = pending or []
        if stage in TERMINAL_STAGES:
            return []
        if stage == "queued":
            return ["stop"]
        if stage == "working":
            return ["steer", "stop"]
        if stage == "needs_you":
            if pending and any(item.kind in ("question", "approval") for item in pending):
                return ["answer", "stop"]
            return ["continue", "stop"]
        if stage == "interrupted":
            return ["continue", "stop"]
        if stage == "failed":
            return ["retry", "stop"]
        if stage == "blocked":
            return ["continue", "stop"]
        if stage == "review_ready":
            return ["continue", "done", "stop"]
        return []

    async def _serialize_task(
        self,
        task: PaTask,
        *,
        detail: bool = False,
        preloaded: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        entry = (preloaded or {}).get(str(task.id))
        if entry is not None:
            session = entry.get("session")
            latest_report = entry.get("latest_report")
            pending = list(entry.get("pending") or [])
            latest_input = entry.get("latest_input")
        else:
            session = await self._session_for(task)
            latest_report = await self._latest_report(task.id)
            pending = await self._pending_attentions(task.id)
            latest_input = await self._latest_input(task.id)
        stage = task.stage
        stage_detail = ""
        if stage == "needs_you" and pending:
            stage_detail = (
                "answer"
                if pending[0].kind == "question"
                else "approval"
                if pending[0].kind == "approval"
                else "review"
            )
        elif latest_report is not None and latest_report.state == "waiting" and not pending:
            stage_detail = "review"
        elif stage == "blocked" and latest_input is not None and latest_input.status == "failed":
            stage_detail = "delivery"
        elif stage == "working" and (task.meta or {}).get("recovering"):
            stage_detail = "recovering"
        elif stage == "review_ready" and latest_report is not None:
            evidence = latest_report.evidence or {}
            if evidence.get("pr") or evidence.get("urls") or evidence.get("pull_request"):
                stage_detail = "pr"
        actions = self.allowed_actions(stage, pending)
        if (task.meta or {}).get("prepare_failed"):
            actions = ["stop"]
        contract = (task.meta or {}).get("deliverable_contract")
        contract_out = dict(contract) if isinstance(contract, dict) else None
        out: dict[str, Any] = {
            "id": str(task.id),
            "title": task.title,
            "goal": task.goal,
            "acceptance": task.acceptance or [],
            "origin": task.origin or {},
            "project_ref": task.project_ref or {},
            "context_refs": task.context_refs or [],
            "deliverable_contract": contract_out,
            "deliverable_preset": (
                contract_out.get("preset") if contract_out is not None else None
            ),
            "context_truncated": bool((task.meta or {}).get("context_truncated")),
            "capability_profile": task.capability_profile,
            "model_binding": task.model_binding,
            "network": getattr(task, "network", None),
            "budget": task.budget or {},
            "approval_policy": task.approval_policy,
            "proactive": task.proactive,
            "stage": stage,
            "stage_detail": stage_detail,
            "allowed_actions": actions,
            "build_session_id": str(task.build_session_id) if task.build_session_id else None,
            "workspace_id": str(task.workspace_id) if getattr(task, "workspace_id", None) else None,
            "session_id": str(task.session_id) if getattr(task, "session_id", None) else (
                str(task.build_session_id) if task.build_session_id else None
            ),
            "build_session_status": session.status if session else None,
            "prompt_revision": (task.meta or {}).get("prompt_revision"),
            "latest_report": serialize_report(latest_report) if latest_report else None,
            "pending_attention": serialize_attention(pending[0]) if pending else None,
            "created_at": _iso(task.created_at),
            "updated_at": _iso(task.updated_at),
            "ended_at": _iso(task.ended_at),
            "meta": {
                k: v
                for k, v in (task.meta or {}).items()
                if k
                in (
                    "last_error",
                    "context_truncated",
                    "had_run",
                    "workspace_mode",
                    "worktree_path",
                    "prepare",
                    "queued_for_slot",
                    "running_jobs",
                    "recovering",
                    "prompt_revision",
                    "skill_roots",
                    "agents_files",
                    "preflight_waived",
                    "memory_snapshot",
                    "memory_preferences",
                    "task_profile",
                )
            },
        }
        if detail:
            reports = (
                await self.db.execute(
                    select(PaTaskReport)
                    .where(PaTaskReport.task_id == task.id)
                    .order_by(PaTaskReport.created_at.desc(), PaTaskReport.id.desc())
                    .limit(30)
                )
            ).scalars().all()
            attentions = (
                await self.db.execute(
                    select(PaAttention)
                    .where(PaAttention.task_id == task.id)
                    .order_by(PaAttention.created_at.desc())
                    .limit(50)
                )
            ).scalars().all()
            events = (
                await self.db.execute(
                    select(PaTaskEvent)
                    .where(PaTaskEvent.task_id == task.id)
                    .order_by(PaTaskEvent.seq.desc())
                    .limit(10)
                )
            ).scalars().all()
            events = list(reversed(events))
            inputs = (
                await self.db.execute(
                    select(PaTaskInput)
                    .where(PaTaskInput.task_id == task.id)
                    .order_by(PaTaskInput.created_at.desc())
                    .limit(30)
                )
            ).scalars().all()
            evidence = (
                await self.db.execute(
                    select(PaEvidence)
                    .where(PaEvidence.task_id == task.id)
                    .order_by(PaEvidence.created_at.desc())
                    .limit(100)
                )
            ).scalars().all()
            out.update(
                {
                    "reports": [serialize_report(row) for row in reports],
                    "attentions": [serialize_attention(row) for row in attentions],
                    "events": [serialize_task_event(row) for row in events],
                    "inputs": [serialize_input(row) for row in inputs],
                    "evidence": [serialize_evidence(row) for row in evidence],
                }
            )
            if (
                contract_out is not None
                and latest_report is not None
                and latest_report.state == "ready"
            ):
                out["preflight"] = await run_preflight(
                    self.db, task, latest_report, contract_out
                )
        return out

    async def _append_event(
        self,
        task_id: UUID,
        event_type: str,
        payload: dict[str, Any],
        *,
        commit: bool = True,
    ) -> PaTaskEvent:
        from .events import append_task_event  # noqa: PLC0415

        return await append_task_event(
            self.db, task_id, event_type, payload, commit=commit
        )

    async def active_task_for_session(self, session: BuildSession) -> PaTask | None:
        """同一会话最多一个活跃工作项：优先 meta 指针，否则取最新非终态任务。"""
        return await resolve_active_task(self.db, session)

    async def list_tasks(
        self,
        user: User,
        *,
        stage: str | None = None,
        project_id: str | None = None,
        workspace_id: str | None = None,
        session_id: str | None = None,
        model: str | None = None,
        q: str = "",
        since: str | None = None,
        until: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        conds = [PaTask.user_id == user.id]
        if getattr(user, "tenant_id", None) is not None:
            conds.append(
                or_(
                    PaTask.tenant_id == user.tenant_id,
                    PaTask.tenant_id.is_(None),
                )
            )
        if stage:
            conds.append(PaTask.stage == stage)
        if project_id:
            try:
                conds.append(PaTask.project_ref["project_id"].astext == str(UUID(str(project_id))))
            except ValueError:
                conds.append(PaTask.project_ref["project_id"].astext == str(project_id))
        if workspace_id:
            try:
                conds.append(PaTask.workspace_id == UUID(str(workspace_id)))
            except ValueError:
                conds.append(PaTask.project_ref["workspace_id"].astext == str(workspace_id))
        if session_id:
            try:
                conds.append(PaTask.session_id == UUID(str(session_id)))
            except ValueError:
                raise HTTPException(status_code=422, detail="session_id 不合法")
        if model:
            conds.append(PaTask.model_binding == model)
        for raw, op in ((since, "since"), (until, "until")):
            if not raw:
                continue
            try:
                dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=f"{op} 不是合法时间") from exc
            conds.append(
                PaTask.created_at >= dt if op == "since" else PaTask.created_at <= dt
            )
        needle = (q or "").strip()
        if needle:
            esc = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            conds.append(
                or_(
                    PaTask.title.ilike(f"%{esc}%", escape="\\"),
                    PaTask.goal.ilike(f"%{esc}%", escape="\\"),
                )
            )
        total = int(
            (
                await self.db.execute(
                    select(func.count()).select_from(PaTask).where(*conds)
                )
            ).scalar_one()
            or 0
        )
        rows = (
            await self.db.execute(
                select(PaTask)
                .where(*conds)
                .order_by(PaTask.created_at.desc(), PaTask.id.desc())
                .offset(offset)
                .limit(limit)
            )
        ).scalars().all()
        return {
            "items": [await self._serialize_task(row) for row in rows],
            "total": total,
            "has_more": offset + len(rows) < total,
            "limit": limit,
            "offset": offset,
        }

    async def get_task(self, user: User, task_id: str) -> dict[str, Any]:
        task = await self._load_task(user, task_id)
        await self._refresh_stage(task, reason="read")
        return await self._serialize_task(task, detail=True)

    async def timeline(
        self,
        user: User,
        task_id: str,
        *,
        before_seq: int | None = None,
        after_seq: int | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        task = await self._load_task(user, task_id)
        limit = max(1, min(int(limit), 500))
        if before_seq is not None and after_seq is not None:
            raise HTTPException(status_code=422, detail="before_seq 与 after_seq 不能同时使用")
        stmt = select(PaTaskEvent).where(PaTaskEvent.task_id == task.id)
        if before_seq is not None:
            rows = list(
                (
                    await self.db.execute(
                        stmt.where(PaTaskEvent.seq < int(before_seq))
                        .order_by(PaTaskEvent.seq.desc())
                        .limit(limit + 1)
                    )
                ).scalars().all()
            )
            has_more = len(rows) > limit
            rows = list(reversed(rows[:limit]))
        elif after_seq is not None and int(after_seq) > 0:
            rows = list(
                (
                    await self.db.execute(
                        stmt.where(PaTaskEvent.seq > int(after_seq))
                        .order_by(PaTaskEvent.seq.asc())
                        .limit(limit + 1)
                    )
                ).scalars().all()
            )
            has_more = len(rows) > limit
            rows = rows[:limit]
        else:
            rows = list(
                (
                    await self.db.execute(
                        stmt.order_by(PaTaskEvent.seq.desc()).limit(limit + 1)
                    )
                ).scalars().all()
            )
            has_more = len(rows) > limit
            rows = list(reversed(rows[:limit]))
        task_out = await self._serialize_task(task)
        reports = (
            await self.db.execute(
                select(PaTaskReport)
                .where(PaTaskReport.task_id == task.id)
                .order_by(PaTaskReport.created_at.asc(), PaTaskReport.id.asc())
            )
        ).scalars().all()
        evidence = (
            await self.db.execute(
                select(PaEvidence)
                .where(PaEvidence.task_id == task.id)
                .order_by(PaEvidence.created_at.asc(), PaEvidence.id.asc())
            )
        ).scalars().all()
        attentions = (
            await self.db.execute(
                select(PaAttention)
                .where(PaAttention.task_id == task.id)
                .order_by(PaAttention.created_at.asc(), PaAttention.id.asc())
            )
        ).scalars().all()
        return {
            "task": task_out,
            "events": [serialize_task_event(row) for row in rows],
            "has_more": has_more,
            "reports": [redact(serialize_report(row)) for row in reports],
            "evidence": [redact(serialize_evidence(row)) for row in evidence],
            "attentions": [redact(serialize_attention(row)) for row in attentions],
        }

    async def control_task(
        self,
        user: User,
        task_id: str,
        body: TaskControlIn,
        *,
        supervisor: Any = None,
    ) -> dict[str, Any]:
        task = await self._load_task(user, task_id, lock=True)
        if body.request_id:
            existing = (
                await self.db.execute(
                    select(PaTaskInput).where(
                        PaTaskInput.task_id == task.id,
                        PaTaskInput.request_id == body.request_id,
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                return await self._serialize_task(task, detail=True)
        session = await self._session_for(task)
        pending = await self._pending_attentions(task.id)
        latest_report = await self._latest_report(task.id)
        stage = await self._derive_stage(task, session, latest_report, pending)
        if task.stage != stage:
            task.stage = stage
        allowed = self.allowed_actions(stage, pending)
        if body.action not in allowed:
            raise HTTPException(
                status_code=409,
                detail=f"当前阶段 {stage} 不允许动作 {body.action}（允许：{', '.join(allowed) or '无'}）",
            )
        if body.action == "done":
            waiver: dict[str, Any] | None = None
            await self._collect_auto_evidence(task)
            contract = (task.meta or {}).get("deliverable_contract")
            if (
                isinstance(contract, dict)
                and latest_report is not None
                and latest_report.state == "ready"
            ):
                preflight = await run_preflight(
                    self.db, task, latest_report, contract
                )
                if not preflight["ok"]:
                    reason = str((body.meta or {}).get("preflight_override_reason") or "").strip()
                    if not reason:
                        messages = "；".join(
                            str(item.get("message") or item.get("code"))
                            for item in preflight["findings"][:5]
                        )
                        raise HTTPException(
                            status_code=409,
                            detail=(
                                f"交付前检查未通过：{messages}。"
                                "请修复后重试，或显式忽略并完成（需填写原因）。"
                            ),
                        )
                    waiver = {
                        "reason": reason[:500],
                        "findings": preflight["findings"][:20],
                        "contract": contract,
                        "waived_at": _now().isoformat(),
                        "waived_by": user.id,
                    }
            task.meta = {**(task.meta or {}), "manually_done": True, "awaiting_new_report": False}
            if waiver is not None:
                task.meta = {**task.meta, "preflight_waived": waiver}
                self.db.add(
                    PluginAudit(
                        tenant_id=user.tenant_id,
                        user_id=user.id,
                        profile="pa-delivery",
                        action="preflight_waive",
                        target=str(task.id)[:255],
                        status="ok",
                        detail={
                            "preset": (waiver["contract"] or {}).get("preset"),
                            "version": (waiver["contract"] or {}).get("version"),
                            "reason": waiver["reason"],
                            "findings": [
                                item.get("code") for item in waiver["findings"]
                            ],
                        },
                    )
                )
            task.ended_at = _now()
            task.stage = "done"
            for item in pending:
                await self.mark_attention_closed(item.id, status="cancelled", response={"resolved_by": "done"})
            await self._append_event(
                task.id, "task/control", {"action": "done", "request_id": body.request_id}
            )
            if waiver is not None:
                await self._append_event(
                    task.id,
                    "task/preflight_waived",
                    {
                        "reason": waiver["reason"],
                        "findings": waiver["findings"],
                        "preset": (waiver["contract"] or {}).get("preset"),
                    },
                )
            await self.db.commit()
            await self._refresh_stage(task, reason="control:done")
            await self._enqueue_memory_reflect(task, source_kind="task_control")
            await self.db.refresh(task)
            if supervisor is not None:
                await self.drain_queued_tasks(user, supervisor=supervisor)
            return await self._serialize_task(task, detail=True)

        if body.action == "stop":
            if session is not None:
                from src.build.dsh import get_supervisor  # noqa: PLC0415

                sup = supervisor or get_supervisor()
                try:
                    await sup.cancel_session(user, str(session.id))
                except Exception:  # noqa: BLE001 取消要尽量落账
                    pass
            task.meta = {**(task.meta or {}), "control_stopped": True, "awaiting_new_report": False}
            task.ended_at = _now()
            task.stage = "cancelled"
            for item in pending:
                await self.mark_attention_closed(item.id, status="cancelled", response={"reason": "stop"})
            await self._append_event(
                task.id, "task/control", {"action": "stop", "request_id": body.request_id}
            )
            await self.db.commit()
            await self._refresh_stage(task, reason="control:stop")
            await self.db.refresh(task)
            if supervisor is not None:
                await self.drain_queued_tasks(user, supervisor=supervisor)
            return await self._serialize_task(task, detail=True)

        if session is None or not task.build_session_id:
            raise HTTPException(status_code=409, detail="任务没有关联构建会话")
        if supervisor is None:
            from src.build.dsh import get_supervisor  # noqa: PLC0415

            supervisor = get_supervisor()
        # 人发来的控制运行占额外优先槽：先持久化标记再交给 Build reserve_run。
        session.meta = {**(session.meta or {}), "pa_human_priority": True}
        await self.db.commit()
        input_text = (body.text or "").strip()
        kind = body.action
        prompt: str
        context_refs: list[dict[str, Any]] | None = None
        context_text = ""
        try:
            if body.action == "steer":
                prompt = input_text
                mode = "steer" if stage == "working" else "queue"
                result = await supervisor.start_turn(
                    user, str(session.id), prompt, None, mode=mode
                )
            elif body.action == "continue":
                if stage == "interrupted":
                    result = await supervisor.continue_session(user, str(session.id))
                    prompt = input_text or "继续完成中断的任务，先检查工作区与 git 状态。"
                else:
                    prompt = input_text or "请继续完成该任务，检查当前工作区状态并继续；完成后提交 pa_task_report。"
                    context_refs = task.context_refs or None
                    context_text = task.context_text or ""
                    result = await supervisor.start_turn(
                        user,
                        str(session.id),
                        prompt,
                        None,
                        mode="queue",
                        **(
                            {"context_refs": context_refs, "context_text": context_text}
                            if context_refs or context_text
                            else {}
                        ),
                    )
            elif body.action == "retry":
                prompt = input_text or (task.meta or {}).get("initial_prompt") or _task_prompt(task)
                prompt, memory_pref_meta = apply_memory_preferences_to_prompt(prompt, user)
                task.meta = {**(task.meta or {}), "memory_preferences": memory_pref_meta}
                context_refs = task.context_refs or None
                context_text = task.context_text or ""
                result = await supervisor.start_turn(
                    user,
                    str(session.id),
                    prompt,
                    None,
                    mode="queue",
                    **(
                        {"context_refs": context_refs, "context_text": context_text}
                        if context_refs or context_text
                        else {}
                    ),
                )
            else:
                raise HTTPException(status_code=422, detail="不支持的控制动作")
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            message = str(exc)
            status = 409 if "正在运行" in message or "不能继续" in message else 503
            raise HTTPException(status_code=status, detail=message) from exc
        finally:
            if session is not None:
                session.meta = {
                    k: v
                    for k, v in (session.meta or {}).items()
                    if k != "pa_human_priority"
                }
                try:
                    await self.db.commit()
                except Exception:  # noqa: BLE001
                    await self.db.rollback()
        input_row = PaTaskInput(
            task_id=task.id,
            request_id=body.request_id,
            kind=kind,
            text=prompt,
            context_refs=context_refs or [],
            status="delivered",
            delivered_at=_now(),
            meta={"control_action": body.action},
        )
        self.db.add(input_row)
        meta = dict(task.meta or {})
        meta.pop("control_stopped", None)
        meta.pop("manually_done", None)
        if body.action == "continue" and stage == "interrupted":
            meta["recovering"] = True
        else:
            meta.pop("recovering", None)
        task.meta = {
            **meta,
            "had_run": True,
            "awaiting_new_report": True,
            "last_run_id": str(result.get("run_id") or ""),
        }
        task.ended_at = None
        task.stage = "working"
        task.updated_at = _now()
        await self.db.commit()
        await self.db.refresh(input_row)
        await self._append_event(
            task.id,
            "task/input",
            {
                "input_id": str(input_row.id),
                "kind": kind,
                "text_len": len(prompt),
                "request_id": body.request_id,
            },
        )
        await self._append_event(
            task.id,
            "task/control",
            {
                "action": body.action,
                "request_id": body.request_id,
                "input_id": str(input_row.id),
                "run_id": result.get("run_id"),
            },
        )
        await self._refresh_stage(task, reason=f"control:{body.action}")
        await self.db.refresh(task)
        return await self._serialize_task(task, detail=True)

    async def delete_task_data(self, user: User, task_id: str) -> dict[str, Any]:
        task = await self._load_task(user, task_id)
        tid = str(task.id)
        title = task.title
        await self.db.delete(task)
        self.db.add(
            PluginAudit(
                tenant_id=user.tenant_id,
                user_id=user.id,
                profile="pa-retention",
                action="task_data_delete",
                target=tid[:255],
                status="ok",
                detail={"task_id": tid, "title": title[:200]},
            )
        )
        await self.db.commit()
        return {"ok": True, "deleted_task_id": tid}

    async def purge_expired_tasks(self, user: User, days: int) -> dict[str, Any]:
        if int(days) <= 0:
            raise HTTPException(status_code=422, detail="days 必须大于 0")
        cutoff = _now() - timedelta(days=int(days))
        rows = (
            await self.db.execute(
                select(PaTask).where(
                    PaTask.user_id == user.id,
                    PaTask.created_at < cutoff,
                )
            )
        ).scalars().all()
        deleted = []
        for task in rows:
            deleted.append(str(task.id))
            await self.delete_task_data(user, str(task.id))
        return {"ok": True, "deleted": len(deleted), "task_ids": deleted}

    async def amy_propose_task(self, user: User, body: AmyProposeIn) -> dict[str, Any]:
        workspace = await self._resolve_workspace(user, {"project_id": body.project_id} if body.project_id else {})
        message = body.message.strip()
        title = (body.title or "").strip()
        if not title:
            first = next((line.strip() for line in message.splitlines() if line.strip()), "任务")
            title = " ".join(first.lstrip("#>*-+ ").split())[:60]
        from src.personal.service import PersonalService  # noqa: PLC0415

        recalled = await PersonalService(self.db).recall(
            user, message, limit=4, companion_id=None
        )
        context_refs: list[dict[str, Any]] = []
        for item in recalled.get("items") or []:
            memory_id = str(item.get("id") or "").strip()
            if memory_id:
                context_refs.append(
                    {
                        "type": "memory_item",
                        "memory_id": memory_id,
                        "label": (item.get("excerpt") or memory_id)[:120],
                    }
                )
                continue
            event_id = str(item.get("event_id") or "").strip()
            if event_id:
                context_refs.append(
                    {
                        "type": "personal_quote",
                        "event_id": event_id,
                        "label": (item.get("excerpt") or event_id)[:120],
                    }
                )
        spec = TaskSpecIn(
            title=title,
            goal=message,
            acceptance=list(DEFAULT_TASK_ACCEPTANCE),
            origin={"source": "amy", "message_excerpt": message[:200]},
            project_ref={"project_id": str(workspace.id), "workspace_mode": "existing"},
            context_refs=context_refs,
            task_profile=body.task_profile,
        )
        from src.build.service import BuildService  # noqa: PLC0415

        project_caps = BuildService.serialize_workspace(workspace)["capabilities"]
        return {
            "spec": spec.model_dump(),
            "project": {
                "id": str(workspace.id),
                "name": workspace.name,
                "root_path": getattr(workspace, "root_path", "") or workspace.path,
                "capabilities": project_caps,
            },
        }

    async def amy_task_summary(self, user: User, task_id: str) -> dict[str, Any]:
        task = await self._load_task(user, task_id)
        latest = await self._latest_report(task.id)
        pending = await self._pending_attentions(task.id)
        evidence = (
            await self.db.execute(
                select(PaEvidence)
                .where(PaEvidence.task_id == task.id)
                .order_by(PaEvidence.created_at.desc())
                .limit(8)
            )
        ).scalars().all()
        return {
            "id": str(task.id),
            "title": task.title,
            "stage": task.stage,
            "summary": latest.summary if latest else "",
            "report_state": latest.state if latest else None,
            "evidence": [serialize_evidence(row) for row in evidence],
            "attention": [serialize_attention(row) for row in pending],
            "build_session_id": str(task.build_session_id) if task.build_session_id else None,
            "next_action": latest.next_action if latest else None,
        }
